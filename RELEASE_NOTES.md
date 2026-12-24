# Summit Form Converter 1.0.1

Turn supplier PDFs — including scans — into spreadsheets you can check against the
printed page. Summit reads the document, lays the values out in tables, marks every
cell that needs a second pair of eyes, and exports to Excel, PDF, CSV or JSON.

A small release on top of 1.0.0: nothing about the file format, the content pack API or
the command line has changed, so a 1.0.0 project opens unchanged.

## New in 1.0.1

- **Choose several tables at once in the Export step.** Click a table, then
  shift-click another for the whole run between them (Ctrl-click adds one), and ticking
  any table in that selection ticks them all. Leaving ten of twelve tables out of an
  export is now two clicks instead of ten. **Tick** and **Untick** do the same for
  whatever is selected, and dragging still reorders.
- **Report a problem or request a feature.** A blue button at the right end of the menu
  bar, and **Help → Report a problem or request a feature…**. Write what went wrong (or
  what you would like), read in full what Summit would send, then choose where it goes:
  a new GitHub issue with the report already written, your own email client, or the
  clipboard. A picture of the window is saved beside the report so you can attach it.
  **Summit sends nothing by itself** — no network call, no telemetry. The report carries
  its own facts (version, install kind, operating system, which OCR tools are present,
  how many tables and open checks the document has); no cell value ever goes, the
  document is named only while that box is ticked, and keys and sign-ins are never read.

`CHANGELOG.md` keeps the running list.

## What it does

Five steps, left to right:

1. **Import** a PDF, a CSV or a saved Summit project.
2. **Organize PDF** — reorder, rotate, duplicate or drop pages in a live preview. Your
   input file is never modified; outputs always go to new files.
3. **Scan options** — pick a content pack, a company profile, how text is recognised
   and at what resolution, then extract.
4. **Edit** — a spreadsheet beside the page it came from. Click a cell and the PDF pane
   jumps to the spot the value was read from. Formulas, row types, subtotals, column
   edits and full undo all behave as you would expect.
5. **Export** — choose which tables go out and in what order, then write `.xlsx`,
   a PDF report, a zip of CSVs, JSON, or a Summit packing list.

**Check marks (✓).** Anything Summit is not certain of — low OCR confidence, a total
that does not reconcile, a value a tool wrote — is marked with its reason, the value it
replaced and where on the page it came from. Marked cells are shaded in Excel and PDF
exports, so a reviewer sees exactly what to look at. Nothing is ever silently guessed:
an unreadable cell is left blank with a note instead.

**Content packs** teach Summit a supplier's layout. They are data, not code: the engine
reads rules, headings and column maps from a pack and reports why a pack matched or
did not. Official packs are licensed separately and are **not** included in this
download.

## Automation and the assistant

Summit can be driven without its window:

- **Command line** — `summit-cli convert IN… --out DIR --export xlsx,pdf,csv,json`
  for unattended conversion, plus `tool`, `tools`, `mcp` and `agent`.
- **MCP server** — Claude Code, Claude Desktop, Codex, Cursor, VS Code and LM Studio
  can drive Summit's 24 tools themselves over stdio.
- **Assistant panel** — a language model working inside the open document: reading
  pages, checking marked cells against the scan, fixing what OCR misread, exporting.
  *Ask before changes* shows every edit as a proposal with its evidence; *Autopilot*
  applies them, marks each one ✓, and offers **Undo run** for the whole run.

The assistant is optional and off until you set it up. You can **sign in with a Claude
Pro or Max subscription** instead of pasting an API key, or point Summit at a model on
your own computer (Ollama, LM Studio, llama.cpp, vLLM, LocalAI, Jan) or at any
OpenAI-compatible service.

## Privacy

- Nothing leaves your computer unless you choose a cloud model **and** agree to what
  that document would send. Summit lists it first, once per provider.
- OCR and extraction always run locally. The PDF file itself is never uploaded.
- API keys and sign-in tokens never reach Summit's settings file, your projects, a log
  or a report; they live in the session, your system keychain, or a file only you can
  read, and are scrubbed from every error message.

## Downloads

| File | For |
|---|---|
| `SummitFormConverter-1.0.1-setup.exe` | Windows 10/11 x64 (build 17763 or newer) — 228 MB, everything included |
| `SummitFormConverter-1.0.1-linux-x86_64-glibc2.44.tar.xz` | Linux, portable per-user install |
| `summit_form_converter-1.0.1-py3-none-any.whl` | Run from source in your own venv |
| `summit-form-converter-1.0.1.tar.gz` | Corresponding source (what the AUR recipe builds) |

The Windows installer is **per-user by default** and needs no administrator rights;
run it elevated if you want it for all users. It never takes over your default PDF
viewer — "Open with" entries are an optional tick box.

**The installer is not code-signed.** Windows SmartScreen will say the publisher is
unknown: choose *More info → Run anyway*, and check the SHA-256 below against the one
printed by the build if you want certainty.

Arch and Artix users: build from the source tarball with the recipe in
`packaging/aur` (`INSTALL.md` has the steps), or use the portable archive.

## Before you start

- **Nothing to install first.** Python, the Qt libraries and the OCR toolchain
  (Tesseract 5.5.6 with English and orientation data, Ghostscript 10.08.1) all travel
  inside the download. Scanned PDFs work on a clean machine with no PATH changes, no
  package manager and no administrator prompt.
- Summit stores its settings per user; projects, exports and packs are your files, in
  folders you choose. Uninstalling leaves them alone.
- Other languages: add the `.traineddata` file you need beside the bundled ones, or
  point Summit at your own Tesseract in **Preferences → Dependencies and Python
  runtime**.

## Known limitations

- The Windows installer in this release was frozen under Wine on Linux. It passes the
  bundled self-test, but validate it on real Windows before relying on it for work.
- The portable Linux archive was built against **glibc 2.44**, so it needs a
  distribution at least that new. On anything older, build the archive yourself on your
  oldest target (`sh build-linux`), or use the wheel.
- Florence-2 (local AI text recognition) is **experimental**, off by default, and
  downloads its model only when you ask.
- Very high scan resolutions (350 DPI and above) can make the table OCR engine emit an
  overlong "word" and fail that page; 300 DPI is the tested default.
- The assistant's sign-in works with Claude Pro and Max. A ChatGPT sign-in is
  recognised but refused: its token is for a different API than Summit speaks, so
  OpenAI needs an API key.

## Licence

Summit Form Converter is free software under the **GPL-3.0-or-later** — see `LICENSE`
and `NOTICE`. The Windows build also carries Ghostscript (AGPL-3.0, Artifex) and
Tesseract (Apache-2.0); their licence texts travel with it, in
`_internal/ocr-tools/ghostscript/doc/COPYING` and `_internal/ocr-tools/tesseract/doc/LICENSE`.
Official content packs are a separate, proprietary product and are not part of this
release. “Summit” names are covered by `TRADEMARKS.md`; Claude, ChatGPT, OpenAI, Ollama
and other names are the marks of their owners and are used only to say what Summit
talks to.

If you redistribute a build, keep the corresponding source as the GPL requires.

## Checksums

```
7990a700f47397a288072e11f526bf16af059011ac02d0a38d02e7c5aefb7340  SummitFormConverter-1.0.1-setup.exe
5d1e50cfd818f0d555ff9b1db915f83def4444a796d9b6b52dc1db348617a93f  SummitFormConverter-1.0.1-linux-x86_64-glibc2.44.tar.xz
4efe9b20a994903bda20827258b9e7fdea159ed1238872d453599fd7b403d0a3  summit_form_converter-1.0.1-py3-none-any.whl
8c0c17dc7d0f8fb2d28c44039bfe3c3949bb7c36e192fabbc883fc605f6e5476  summit-form-converter-1.0.1.tar.gz
```

Rebuild any of them yourself: `sh build-windows`, `sh build-linux`, or the Arch recipe
in `packaging/`. Verify a download with `sha256sum <file>`.
