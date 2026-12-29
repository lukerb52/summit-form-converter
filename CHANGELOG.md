# Changelog

Summit Form Converter. Dates are the day the version was tagged.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the
project uses [semantic versioning](https://semver.org/): a patch release changes no
file format, no pack API and no command line.

## [1.0.3] — unreleased

### Fixed

- **Sign in with ChatGPT now offers your plan's models.** Summit asked ChatGPT for its
  model list as an old Codex version, so a Plus plan saw only gpt-5.5, which was then
  refused as “not available for this user”. Summit now asks as a current Codex, lists
  every model the plan offers with the plan's default first, and sends the same client
  details Codex does. Press **List models** again after updating.

### Changed

- **ChatGPT models keep up without a Summit update.** Once a day, when you use a ChatGPT
  sign-in, Summit checks GitHub for the latest Codex release and asks ChatGPT as that
  version, so new models show up in **List models** on their own. Models that this
  Summit release was never tried with are flagged as new: they may not work fully until
  Summit is updated. `SUMMIT_CODEX_RELEASES_URL=` (empty) turns the check off.

## [1.0.2] — 2026-12-28

### Added

- **Sign in with ChatGPT.** A ChatGPT plan can now drive the assistant without an
  API key, like a Claude subscription: AI settings → **Sign in with ChatGPT** opens
  your browser, which comes back to Summit by itself. Summit talks to ChatGPT's Codex
  service the way the Codex CLI does, so use counts against your plan's Codex limits.
- **Exported files show in the Assistant chat**, with **Open**, **Show in folder** and
  **Copy path**, and the Assistant can **Pop out** into a window of its own.
- **The Assistant chat reads like a terminal agent.** Each tool call is one line that
  spins while it runs and turns into a tick or a cross; a working line shows what the
  model is doing, the time and the tokens, and **Esc** stops it. The model's plan is a
  to-do list. Lines fade in and the chat follows the newest one unless you scroll up
  (`SUMMIT_REDUCE_MOTION=1` turns motion off). The run summary no longer repeats the
  answer above it.
- **Guided conversion: make a PDF look like an example you have.** File → **Guided
  conversion…** (or **Convert like an example…** on the Import step) takes the PDF and a
  PDF, workbook or CSV that looks the way you want. The assistant works through Import,
  Organize PDF, Scan options, Edit and Export while the window follows it step by step,
  and it stops before each step until you press **Continue**. The example only sets the
  layout: every value comes from your PDF.
- **File → New** (Ctrl+N) closes the open document and starts empty. It asks you to
  save unsaved changes first.
- **Update** in the menu bar (also **Help → Check for updates…**) shows this version and
  how Summit was installed, and asks GitHub for the latest release. A newer release
  shows its notes and how to update this kind of install; **Download** opens the
  matching file in your browser. Summit checks only when you open the window.

### Fixed

- AI settings now use a sign-in kept from an earlier session. Before, the dialog could
  stay on Ollama with no model next to “✓ Signed in to Claude”, and **List models**
  asked a local Ollama instead of Claude.
- Long messages in the Assistant chat wrap instead of being cut off at the bubble's
  edge.

## [1.0.1] — 2026-12-24

### Added

- **Choose several tables at once in the Export step.** Click a table, then
  shift-click another for the whole run between them (Ctrl-click adds one), and
  ticking any table in that selection ticks them all. Leaving ten of twelve tables
  out of an export is now two clicks instead of ten. **Tick** and **Untick** buttons
  do the same for whatever is selected, and dragging a selection still reorders it.
- **Help → Report a problem or request a feature…** Write what went wrong (or what
  you would like) at the top, see in full what Summit would send, and choose where it
  goes: a new GitHub issue with the report already written, your own email client, or
  the clipboard. A picture of the window is saved beside the report so it can be
  attached, and Summit sends nothing by itself — no network call, no telemetry. What
  it collects is its own facts: version, install kind, operating system, which OCR
  tools are present, how many tables and open checks are in the document. Cell values
  never go; the document is named only while **Include the document's name** is
  ticked; keys and sign-ins are never read. The same reporter is one click away as a
  blue **Report a problem** button at the right end of the menu bar.

## [1.0.0] — 2026-12-22

First public release.

### Added

- Five-step workflow: Import, Organize PDF, Scan options, Edit, Export, with the
  source page beside the spreadsheet and ✓ marks on every value that needs checking.
- Content packs: supplier layouts as data, installed from a `.summitpack` archive or
  a directory, enabled and removed in **Content packs → Manage content packs…**
- Exports: `.xlsx`, PDF report, a zip of CSVs, JSON, and the Summit packing list;
  **Tables to export** picks which tables go out and in what order.
- Automation: `summit-cli convert | tool | tools | mcp | agent`, an MCP server for
  agent apps, and the in-app Assistant with sign-in to a Claude Pro or Max
  subscription, an API key, or a model on your own computer.
- Windows installer with Python, Qt, Tesseract and Ghostscript inside it; an Arch
  package; a portable Linux archive; a wheel.
