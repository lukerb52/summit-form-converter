# Summit Form Converter 1.0.3

Turn supplier PDFs — including scans — into spreadsheets you can check against the
printed page. Summit reads the document, lays the values out in tables, marks every
cell that needs a second pair of eyes, and exports to Excel, PDF, CSV or JSON.

This is a small release that fixes **Sign in with ChatGPT**. Since 1.0.2, a ChatGPT
plan could only see gpt-5.5, and ChatGPT then refused it. As with 1.0.2, nothing about
the file format, the content pack API or the command line has changed, so earlier
projects open unchanged.

## Fixed in 1.0.3

- **Sign in with ChatGPT now offers your plan's models.** Summit asked ChatGPT for its
  model list as an old version of OpenAI's Codex CLI. A Plus plan therefore saw only
  gpt-5.5, which was then refused as “not available for this user”. Summit now asks as
  a current Codex, lists every model your plan offers with the plan's default first,
  and sends the same client details Codex does. After updating, open AI settings and
  press **List models** again.

## Changed in 1.0.3

- **ChatGPT models keep up without a Summit update.** ChatGPT shows a client only the
  models its Codex version knows about. So once a day, when you use a ChatGPT sign-in,
  Summit checks GitHub for the latest Codex release and asks ChatGPT as that version.
  New models then appear in **List models** on their own.
- **New models are flagged.** A model that this Summit release was never tried with is
  named under **List models** (and in its tooltip) as one that may not integrate fully.
  **Test connection** says the same. It may work, but if it misbehaves, pick an
  unflagged model until a Summit update catches up.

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
- **Update** asks GitHub for the latest Summit release only when you open it. The
  request sends nothing about you or your documents.
- With a ChatGPT sign-in, Summit asks GitHub for the latest Codex release at most once
  a day. That request also sends nothing about you or your documents.
  `SUMMIT_CODEX_RELEASES_URL=` (set to nothing) turns it off.

## Downloads

| File | For |
|---|---|
| `SummitFormConverter-1.0.3-setup.exe` | Windows 10/11 x64 (build 17763 or newer), everything included |
| `SummitFormConverter-1.0.3-linux-x86_64-glibc2.44.tar.xz` | Linux, portable per-user install |
| `summit_form_converter-1.0.3-py3-none-any.whl` | Run from source in your own venv |
| `summit-form-converter-1.0.3.tar.gz` | Corresponding source (what the AUR recipe builds) |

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
  OpenAI API key still does. Models flagged as new in **List models** haven't been
  tried with this release.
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
