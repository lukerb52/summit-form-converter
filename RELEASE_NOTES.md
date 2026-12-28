# Summit Form Converter 1.0.2

Turn supplier PDFs — including scans — into spreadsheets you can check against the
printed page. Summit reads the document, lays the values out in tables, marks every
cell that needs a second pair of eyes, and exports to Excel, PDF, CSV or JSON.

This release is mostly about the assistant. You can now show it the result you want and
watch it convert a PDF to match, step by step, and it can run on a ChatGPT plan. As with
1.0.1, nothing about the file format, the content pack API or the command line has
changed, so earlier projects open unchanged.

## New in 1.0.2

- **Guided conversion: make a PDF look like an example you already have.** File →
  **Guided conversion…**, or **Convert like an example…** on the Import step. Pick the
  PDF, then a PDF, workbook or CSV laid out the way you want, and add any notes. The
  assistant works through Import, Organize PDF, Scan options, Edit and Export, and the
  window moves to each step as it goes. A bar of five steps shows where it is. By
  default it stops before each step until you press **Continue**, so you can see what it
  is about to do. The example only sets the layout, and every value comes from your
  PDF. The example file is never changed.
- **Sign in with ChatGPT.** A ChatGPT plan (Plus, Pro, Business, Edu or Enterprise) can
  now run the assistant without an API key, as a Claude subscription already could. In
  AI settings, choose **Sign in with ChatGPT**. Your browser opens, and it hands back to
  Summit when you're done. Summit uses ChatGPT's Codex service, so use counts against
  your plan's Codex limits.
- **A clearer assistant chat.** Each tool call is one line that spins while it runs,
  then turns into a tick or a cross. A working line shows what the model is doing, how
  long it has taken and how many tokens it has used. **Esc** stops it. The model's plan
  appears as a to-do list. New lines fade in, and the chat follows the newest one unless
  you scroll up (`SUMMIT_REDUCE_MOTION=1` turns the motion off).
- **Exported files appear in the chat** with **Open**, **Show in folder** and **Copy
  path**. **Pop out** moves the assistant into a window of its own, and **Dock** puts it
  back.
- **File → New** (Ctrl+N) closes the open document and starts with an empty one. It
  asks you to save unsaved changes first.
- **Update**, in the menu bar (also **Help → Check for updates…**), shows the version
  you have, how Summit was installed, and the latest release on GitHub. If a newer one
  is out, it shows the release notes and how to update your kind of install, and
  **Download** opens the right file in your browser. Summit checks only when you open
  this window, never in the background.

## Fixed in 1.0.2

- A sign-in kept from an earlier session is now used when you open AI settings.
  Before, the dialog could stay on Ollama with no model, next to “✓ Signed in to
  Claude”, and **List models** asked a local Ollama instead of Claude.
- Long messages in the chat now wrap instead of being cut off at the bubble's edge.
- The summary after a run no longer repeats the answer shown just above it.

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
  can drive Summit's 25 tools themselves over stdio.
- **Assistant panel** — a language model working inside the open document: reading
  pages, checking marked cells against the scan, fixing what OCR misread, exporting.
  *Ask before changes* shows every edit as a proposal with its evidence; *Autopilot*
  applies them, marks each one ✓, and offers **Undo run** for the whole run.

The assistant is optional and off until you set it up. You can **sign in with a Claude
Pro or Max subscription or a ChatGPT plan** instead of pasting an API key, or point
Summit at a model on your own computer (Ollama, LM Studio, llama.cpp, vLLM, LocalAI,
Jan) or at any OpenAI-compatible service.

## Privacy

- Nothing leaves your computer unless you choose a cloud model **and** agree to what
  that document would send. Summit lists it first, once per provider.
- OCR and extraction always run locally. The PDF file itself is never uploaded.
- API keys and sign-in tokens never reach Summit's settings file, your projects, a log
  or a report; they live in the session, your system keychain, or a file only you can
  read, and are scrubbed from every error message.
- **Update** asks GitHub for the latest release only when you open it. The request
  sends nothing about you or your documents.

## Downloads

| File | For |
|---|---|
| `SummitFormConverter-1.0.2-setup.exe` | Windows 10/11 x64 (build 17763 or newer), everything included |
| `SummitFormConverter-1.0.2-linux-x86_64-glibc2.44.tar.xz` | Linux, portable per-user install |
| `summit_form_converter-1.0.2-py3-none-any.whl` | Run from source in your own venv |
| `summit-form-converter-1.0.2.tar.gz` | Corresponding source (what the AUR recipe builds) |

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
- Signing in with ChatGPT uses the same service as OpenAI's Codex CLI. That service
  isn't a published API, so it can change without notice. If it stops working, an
  OpenAI API key still does.
- Guided conversion is only as good as the model behind it. A small local model may
  skip steps or lose track. Keep **Stop before each step** on until you trust it, and
  check the export as you would any other.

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
```

Rebuild any of them yourself: `sh build-windows`, `sh build-linux`, or the Arch recipe
in `packaging/`. Verify a download with `sha256sum <file>`.
