# AGENTS.md — read this first

Handoff notes for any AI coding agent (Claude, Codex, Gemini, Copilot, Cursor,
agentty, …) working on this project. `CLAUDE.md` and `GEMINI.md` only point
here, so this is the single source of truth.

**Record user intentions.** Whenever the user declares an intention for Summit,
record it in this file or the appropriate durable project file. Keep pending
work in *Open items / plan* and move verified outcomes to *Current state*.

**Keep it current.** When you finish a task, update *Current state* and *Open
items* below. Delete items that are done; do not leave stale claims. Verify a
fact before you record it here.

Last updated: 2026-12-28.

---

## What this is

**Summit Form Converter**: a PyQt6 desktop app that turns PDFs (including
image-only scans) and CSVs into editable tables, then exports them. It is
licensed GPL-3.0-or-later. It runs fully locally: documents are never uploaded.

Supplier-specific extraction rules live in **content packs**, a sibling
repository at `../sfp_content_packs`. Packs are data-only JSON under a
proprietary licence and are distributed separately from the app. The format
contract is `PACK_FORMAT.md` in this repo.

### Workflow (sidebar steps, Alt+1…Alt+5)

1. **Import**: pick a PDF/CSV/`.summitfc` project. A PDF stays on step 1 in
   a titled preview. **Add PDF to document…** appends pages and goes to step 2.
2. **Organize PDF** (`pdforganizer.py`): arrange pages with a live preview,
   without modifying inputs. **Next: Scan options** does not start extraction.
3. **Scan options**: choose pack, company profile, text recognition and scan
   resolution. **Extract data** publishes the current page plan and starts the
   worker. Rescan offers live here too. CSVs and saved projects do not run OCR.
4. **Edit** (`datastudio.py` spreadsheet plus a source-PDF pane with review). Below
   the page view sits the **selected cell preview** (`pdfsourceview.SourcePreview`):
   the cell's own area of the page, amber-outlined and enlarged. It is how a doubtful
   value is checked without leaving Summit, so treat it as essential, not decoration.
   It has **its own zoom**, independent of the page view above it: `2×` by default,
   `−` / `+` buttons stepping 1, 1.5, 2, 3, 4, 6, 8, a label that reads the scale and
   clicks back to 2×, and Ctrl+wheel over the crop. `zoomChanged` makes
   `MainWindow._render_source_crop` render the page again at `1.5 × zoom` from PDF
   points (never enlarge the old bitmap, or the digits blur), with the context margin
   in points so zooming shows more detail rather than more page. The scale is saved as
   `source_crop_zoom`; **Zoomed crop** (`show_source_crop`) still decides whether the
   preview is shown at all.
5. **Export**: **Tables to export** (`export_tables.py`) ticks and orders the tables
   every format writes; default is every table in the Edit selector's order. Several
   tables are chosen at once as in a file manager (shift-click a run, Ctrl-click to
   add): ticking one of a selection ticks them all (`_spread`), and **Tick** /
   **Untick** do the same for the selection. The page
   sits in a scroll area so short windows scroll instead of squeezing its cards.

### Repository layout

The root holds only what a person runs: `run.sh`/`run.bat` (start from source) and
`build-linux`/`build-windows` (plus `.cmd` twins), next to the docs and
`pyproject.toml`/`requirements.txt`. **Keep it that way**; put new code in a folder.

| Folder | Contents |
|---|---|
| `src/` | Application modules, flat (no package): `import gui` as before. `main.py` is the entry point; `pyproject.toml` maps it with `package-dir = {"" = "src"}`. |
| `tests/` | Test suite plus `testsamples.py`. `tests/__init__.py` puts `src/` and `tests/` on `sys.path`. |
| `packaging/` | Build driver (`build.py`), PyInstaller spec, installers, AUR recipe, `release_check.py`, and `release.py` — the GitHub release driver behind the root `release.sh` / `release.bat` (preflight: gh signed in, `master`, clean tree, notes/CHANGELOG name the version, tag/release absent; builds what `dist/` lacks — wheel, source tarball, `build.py linux`/`windows` — or with `--ci` takes the installer and portable archive from the tag's Actions runs; `release_check --public` on wheel and tarball; fresh sums into the notes' Checksums block, never into `RELEASE_NOTES.md`; asks, then tags, pushes, `gh release create`; `--append` adds a second machine's files; `--dry-run`). Tests: `test_release_script.py` (fake git/gh). |
| `tools/` | Developer utilities (`benchmark_ocr.py`, `ai_eval.py`). |

For a source run `appinfo.bundle_root()` is the checkout (not `src/`), so bundled
`ocr-tools/`, `models/` and the sibling pack checkout resolve from there.

### Key modules (in `src/`)

| Module | Role |
|---|---|
| `gui.py` | `MainWindow` (~2.8k lines): steps, import options, header, PDF pane |
| `pdforganizer.py` | Step 2: immutable page plan, toolbar with painted icons, staged preview |
| `pdfsourceview.py` | `ZoomPdfView` (Ctrl+wheel zoom about the pointer, shared by steps 2 and 3), `SourcePdfView` (the provenance overlay) and `SourcePreview` (the selected cell, enlarged, with its own zoom) |
| `pdftotable.py` | Extraction **in a subprocess** (`CamelotThread` → worker). Auto mode and DPI comparison live here |
| `tableocr.py` | Table-aware OCR (Tesseract + OpenCV). `DPI_CHOICES`, `AUTO_DPI`, `AUTO_RECOGNITION` |
| `ocrpdf.py` | Whole-page OCR via the external `ocrmypdf` |
| `packengine.py` | Pack recognition (`recognize`) and extraction (`extract_pages`, `parse_pages`); profiles (`apply_profile`, `apply_table_profile`, `remove_profile`) |
| `contentpacks.py` | Pack loading/validation/build; `CAPABILITIES` set |
| `packinglist.py` | Summit packing-list report: bundle field vocabulary (`REQUIRED_BUNDLE_FIELDS`, exact `HEADING_NAMES`), Edit report table, PDF/Excel writers |
| `packinglist_dialog.py` | **Make Summit packing list…**: pick the sheet and the column for each bundle field |
| `export_tables.py` | Export step **Tables to export**: `plan()` (choice + Edit order → export order), `subset()` for JSON/manifest, the tick-and-drag panel |
| `supplemental_tallies.py` | Optional per-bundle tally sheet (the `supplemental-tallies` capability) |
| `savefile.py` | `.summitfc` project zip. **Embeds the source PDF bytes**, not a path |
| `ai_assistant.py` | Rule-based helpers behind **Auto clean** and the field map (**no chat UI; not an ML model**) |
| `exporters.py` | The Export step's writers as functions of `(bundle, names, path)`: Excel, PDF report (`report_html` + `print_html`), CSV zip, JSON; `cell_needs_recheck`. `MainWindow._write_*` are thin wrappers |
| `prompter.py` | Every dialog in `gui.py`, the organizer, guided review and Data Studio: Qt dialogs for a person; under `prompter.automated(...)` answers by key or the Esc answer, recorded, never shown |
| `bugreport.py` | **Help → Report a problem or request a feature…** (and the blue **Report a problem** button in the menu bar's right corner): `collect` (this install, this machine, this document — never a cell value, never a key), `report_text`, `ReportDialog` (what the person writes first, then a full preview), `issue_url` / `mail_url` (a GitHub issue or the person's own mail client), a window picture saved beside the report. Summit sends nothing itself |
| `updates.py` | **Update** in the menu bar (and **Help → Check for updates…**): `UpdateDialog` shows `appinfo.__version__`, `install_method()` (windows / portable / package / checkout / pip, from `appinfo.install_kind`) and the latest GitHub release (`fetch_latest`, one anonymous GET of `/releases/latest` on a thread, only when the window opens or **Check again** is pressed; never in the background, never under automation). A newer release shows its notes, `HOW_TO_UPDATE` for this install, and **Download** opens the matching asset (`asset_for`) in the browser; nothing is installed by Summit. Tests: `test_updates.py` (no network) |
| `automation_session.py` | `HeadlessSession` (offscreen `MainWindow`, private copy of the user's settings, prompts automated always or only during calls) and `GuiSession`: allowed folders, input protection, one undo step per tool call, ✓ marks with provenance, jobs (`start_job`/`run_job`/`poll_jobs`) for work that outlives a call, front-end hooks `on_wait`, `confirm`, `call_seconds` |
| `automation_tools.py` | Tool registry (25 tools, JSON schemas, validator, access classes read/run/edit/write, MCP annotations, result caps); `call(session, name, args)`, `call_with_images` (rendered pages come back separately) |
| `page_images.py` | `Pages.from_plan(organizer.plan())` / `Pages.from_file(pdf)`: pages as JPEGs (≤ 1.15 MP), zoomed regions (≤ 400 DPI, cell outlined), page text, ignore regions outlined; never writes |
| `mcp_server.py` | MCP over stdio (JSON-RPC 2.0, revisions 2024-11-05 to 2025-11-25; a 2026-07-28 `server/discover` probe gets "Method not found"): tools, prompts, progress, cancellation, roots, elicitation, logging; `claim_stdout` keeps stray output off the protocol |
| `automation_cli.py` | `convert`, `tool`, `tools`, `mcp`, `agent` commands; `main.py` dispatches them before any window (Windows: `summit-cli.exe`) |
| `llm_providers.py` | Model providers on stdlib `urllib` alone: `openai`, `anthropic`, `ollama` adapters plus the `JsonText` wrapper for models without tool calls; 17 presets, keys (env/keychain/session), OAuth sign-in (`OAUTH`, `sign_ins`, `SignIn`, `access_token`) with its own store (session, OS keychain or `tokens_file()`), SSE streaming, retries, cancel, images, prompt caching, `test_connection`, `locality`, `CLOUD_SENDS` |
| `llm_agent.py` | The agent loop: `Agent(session, provider, mode='autopilot'|'propose', pdf_view=…)`, the permission gate, proposals (`pending_proposals`/`apply_proposal`/`reject_proposal`), step/time/token limits, stop and steering, page attachment and context fitting, `needs_person` |
| `llm_panel.py` | The Assistant pane: `AssistantPanel` (a chat window laid out like a terminal agent — a gutter mark per line, **Copy** / **Copy as Markdown**, rendered Markdown, Enter to send, **New chat**, **Copy chat**, mode switch, streaming, tool and proposal cards, file cards with **Open** / **Show in folder**, run summary with **Undo run**, steering, starter prompts, **Pop out** / **Dock**), `AssistantWindow` (the popped-out window), `Bridge` (the agent thread's window work marshalled to the GUI thread), `AiSettingsDialog` (sign-in drop-down first; key, provider, address and limits under **Advanced**), `SignInCodeDialog`/`ask_for_code` (the pasted code, link in a copyable box) and the `ai/…` settings helpers |
| `chat_motion.py` | The chat's painted marks and motion: `Glyph` (gutter marks, spinner, pulse), `Shimmer` (the working verb), `fade_in`, `Follow` (glide to the end, let go on scroll-up), `enabled()` (off under automation or `SUMMIT_REDUCE_MOTION=1`) |
| `guided.py` | Guided conversion without a window: the five stages, `STAGE_OF_TOOL` / `stage_of`, `example_problem`, `task` (what the model is asked), `shown` |

## Running and testing

- Use the dev virtualenv at `.venv/`. Launch with `run.sh`/`run.bat`, or `.venv/bin/python src/main.py`.
- Tests run from the checkout root: `XDG_CACHE_HOME=/tmp/sc .venv/bin/python -m pytest tests/<files> -q`,
  or without pytest `python -m unittest tests.test_export_tables`. The build runs
  `python -m unittest discover -q` (all of `tests/`). GUI tests set `QT_QPA_PLATFORM=offscreen` themselves.
- **Do not run the whole suite casually.** The dependency/OCR/packaging tests
  build virtualenvs and ran for over 14 minutes. Run the suites your change
  touches, for example: `tests/test_pdforganizer.py tests/test_workspace_ux.py
  tests/test_pdftotable.py tests/test_packengine.py tests/test_contentpacks.py
  tests/test_tableocr.py tests/test_sidebar.py tests/test_session_safety.py
  tests/test_datastudio.py`.
- Content packs: `PYTHONPATH=src .venv/bin/python -m packengine test ../sfp_content_packs/packs/<pack>`
  runs every `tests/*pages.json` fixture against its `expected*.json`.
  Build an installable archive with
  `PYTHONPATH=src .venv/bin/python -m contentpacks build <pack-dir> <out>.summitpack`.
  Archives are gitignored.
- **The tests never touch the person's own AI credentials.** `tests/__init__.py` points
  `SUMMIT_AI_MODELS_FILE` and `SUMMIT_AI_TOKENS_FILE` at a throwaway folder for the whole
  run, and the three AI test cases patch both plus `llm_providers._keyring` to their own
  temp folder. Without that, a developer who is signed in fails
  `test_the_sign_in_is_offered_first_and_the_key_is_hidden` on their machine alone (the
  button reads “Signed in”) — which is how a `build-windows` run died once. Any new test
  that reaches `find_tokens`/`store_tokens` must isolate the same way.
- **A build runs against clean settings** (`packaging/build.py: build_env`): the unit
  tests and the frozen app's smoke run get `XDG_CONFIG_HOME` (QSettings: preferences,
  cloud consent, AI settings) and the two AI files pointed at `build/clean-settings`, so
  a build neither depends on nor changes the live session. `--live-settings` opts back
  in. Any new build step that runs Summit or its tests must take its environment from
  `build_env(args, …)`, never `dict(os.environ, …)`.
- **New module?** Put it in `src/` and add it to `py-modules` in `pyproject.toml`, or
  installed builds will not ship it. New tests go in `tests/`.
- In a sandbox, the real `~/.config` and `~/.local/share` may be hidden. Point
  `XDG_DATA_HOME`/`XDG_CONFIG_HOME`/`TMPDIR` at workspace folders when testing
  the managed runtime.
- Command line (no window): `python src/main.py convert IN… --out DIR [--export
  xlsx,pdf,csv,json,packing-list-pdf,packing-list-xlsx] [--recognition table --resolution 300]
  [--project] [--overwrite] [--default-settings]`; `… tool NAME --args JSON --open FILE
  [--root DIR] [--save P.summitfc] [--images DIR]`; `… tools [--core]`; `… mcp --root DIR
  [--window] [--read-only] [--overwrite] [--call-seconds N]`. Exit 0 clean, 2 needs review,
  1 failed. Client setup for MCP: `AUTOMATION.md`.
- `tests/test_automation_tools.py`, `test_automation_cli.py` and `test_mcp_server.py` run
  with every Qt dialog patched to fail (the non-interactive guard). `test_mcp_server`
  starts `automation_cli.py mcp` on pipes, and runs the server in-process (serve() on the
  Qt thread, the client on another) for progress, cancellation, roots, elicitation and
  `--window`; `test_page_images` checks renders against the page plan. Proof that `convert` writes the Export
  step's files: `SUMMIT_REFERENCE_TESTS=1 … -m unittest tests.test_automation_cli`
  (opt-in, ~15 min: each reference scan is extracted twice; or name files, e.g.
  `SUMMIT_REFERENCE_TESTS=Goodfellow.pdf`).

## Hard rules (do not break these)

1. **Never modify a user's input file.** Outputs go to new files. The organizer
   publishes with `os.link` (atomic, never overwrites) and refuses to target an input.
2. **OCR and extraction run locally; a cloud AI only by consent.** Reading documents
   never needs the network. Document content (page images, page text and tables) goes
   to a cloud model only when the user picks a cloud provider and agrees to what is
   sent (`llm_providers.CLOUD_SENDS`; the CLI needs `--send-to-cloud`). A provider on
   this machine sends nothing away (`llm_providers.locality`). Over MCP, Summit itself
   connects to nothing: the agent app passes tool results to its own model, which
   `AUTOMATION.md` and the README say plainly. Keys never reach QSettings, projects,
   logs or transcripts, and neither do sign-in tokens: a key lives in the session or the
   OS keychain, a sign-in in the session, the OS keychain or `llm_providers.tokens_file()`
   (0600, Summit's own folder) when the machine has no keychain, and both are scrubbed
   from every error (`Http.secrets`).
3. **Packs are data, not code.** Never put supplier-specific logic in the engine.
4. **Never invent values from OCR.** Do not coerce `84` into `8/4`. Leave the
   cell blank and add a review reason instead. Printed-total reconciliation is
   the main check on scans.
5. **Migrate settings; don't reinterpret them.** `table_ocr` used to be a bool
   and is now `False`/`True`/`'auto'`. A stored `true`/`false` keeps its old
   meaning, and only an unset value gets the new default
   (`MainWindow._stored_recognition_mode`).
6. **Shortcuts in step 2 are widget-scoped** (`WidgetWithChildrenShortcut`) and
   must not shadow app keys. In particular **Ctrl+S is "Save project"**.
7. **Every dialog goes through `prompter`** (`prompter.question(..., key=...)`,
   `information`/`warning`/`critical`, `save_file_name`, `exec_dialog`, …), never
   `QMessageBox`/`QFileDialog`/`QInputDialog`/`.exec()` directly. Automation runs
   the same window, so a direct dialog would hang a headless session. A custom
   question dialog checks `prompter.active()` first and returns `prompter.decide(key, …)`.
   Keys are stable names that automation answers (`automation_session.DEFAULT_ANSWERS`).
8. **Automation edits like a person and is checked by one.** Tools change tables
   through `commit_sheet_change`, export through `_export_selection()`, and every
   cell a tool writes gets a ✓ mark plus `sheet_provenance` (who, tool, reason,
   previous value). Tools never clear ✓ marks and never write over an input file.
9. **Change only what was asked, especially in packs.** A request to change a pack,
   a profile or an output is about the thing named, not its neighbours: leave every
   other sheet, column, row type, total, style and behaviour exactly as it was. What
   already works is a known-good result someone relies on — do not "improve" it in
   passing, do not reshape a sheet because a goal document shows another layout, and
   do not delete code that looks dead on the way. If the request seems to imply a
   wider change, do the asked-for part, say what else it would touch, and let the user
   decide. (2026-12: the Bundle Tallies sheet was asked for; the packing-list sheet was
   reshaped at the same time and had to be reverted — its tests were the proof it was
   already right.)

### Qt gotchas that cost time

- `QListWidget` in `ExtendedSelection` mode: `setCurrentRow()` moves the cursor
  but **does not select**. Use `PageOrganizer.select(*rows)` and set selection explicitly.
- `QPdfView(...)` requires an explicit parent argument (`QPdfView(None)` is fine).
- `QPainter.drawLine` has no float overload. Pass `QPointF`s.
- `QPdfDocument` keeps its file open. Close it before deleting the file (Windows).
- Tests that leave a dirty organizer pop a modal on close and **hang the
  suite**. `test_workspace_ux.WorkspaceUXTests.dispose` patches
  `QMessageBox.question`, so keep that.
- The organizer's discard prompt answers `Discard`, not `Yes`.
- Checkable item-view rows (`ItemIsUserCheckable`) draw Fusion's check box in the
  view's base colour: under the dark style sheet an unticked box is invisible. Give
  the view `workspace_widgets.TickBoxDelegate` (Tables to export, Subtotal dialog).
  Plain `QCheckBox` widgets have the same problem (measured contrast 5 of 255 on the
  Export step); use `workspace_widgets.TickBox`, which paints the same themed box.
- Never patch a Qt class for the whole process in a test (`QDialog.exec = ...`); use
  `patch.object` in a `with`. One leaked patch silently broke every later dialog test
  in a `discover` run. An exception raised inside a `QTimer` callback **aborts** the
  test process, so timer callbacks in tests should record, not assert.

## How OCR and extraction choose (step 3)

- **Text recognition** (default **Auto — compare both**): runs a whole-page
  OCRmyPDF pass (into a temp copy inside the worker) *and* table-aware OCR,
  then keeps the better result.
- **Scan resolution** (default **Auto — compare all**): table-aware OCR at
  300/350/400 DPI, keeping the best. Accuracy is *not* monotonic in DPI: on the
  Turman sample, 300 is right, 350 drops a row, and 400 fails recognition.
- Scoring (`pdftotable._ocr_score`), in priority order: a pack recognized the
  document → printed totals reconcile → more rows → fewer review flags → lower DPI.
- A failed attempt is recorded, not fatal. Identical failures are collapsed
  into one message. The worker's OCR time budget is 240 s × the number of passes
  (`_table_ocr_timeout`); Florence gets 3,600 s plus 120 s for loading.
- Masked ignore-regions **force table-aware OCR**: a text layer under a white
  box is never trusted.
- **Florence-2 local AI (experimental)** (`FLORENCE_RECOGNITION = 'florence'`):
  table-aware OCR whose crops are read by `florenceocr.FlorenceRecognizer`
  (Tesseract still does OSD). Explicit only: **never part of Auto**. One
  resolution (Auto → `FLORENCE_DPI` 300). The model folder reaches the worker
  via `SUMMIT_FLORENCE_MODEL`, with `HF_HUB_OFFLINE=1`; 120 s per-region limit.
  Without a model or torch, extraction refuses; it never falls back to Tesseract.

## Sample files (`../sfp-content-packs/reference_pdfs`)

Real documents, by role then document type: `input/<type>/` is what suppliers
send, `goal/<type>/` is what Summit makes from them. Tests find them with
`testsamples.reference_pdf(type, name, role='input')`.

```
reference_pdfs/
  input/invoice/        Invoice_INV73765_….pdf
  input/packing_list/   Goodfellow, dimension, oakcrest, olympic, scan11-18-2026-123926, t&s
  goal/packing_list/    Summit_Packing_List_30147.pdf
```

Automatic pack detection on each input, reading the scans at 300 DPI
(goodfellow-tallies 1.1.0, dimension-bundle-tallies 1.5.0, turman-mercer 1.0.0,
turman-mercer-packing-list 1.2.0):

| File | What it is | What happens now |
|---|---|---|
| scan11-18-2026-123926 | Turman Mercer: invoice, packing list, 2 tally pages | Both Turman packs match, so it falls back to a plain table unless you pick the pack or the Summit profile (open item 1) |
| Goodfellow | Detailed Tallys, 2 pages, rotated | Goodfellow pack: 17 tallies |
| dimension | Dimension Milling, 14 bundles, one per page | Dimension pack (see below) |
| oakcrest | Oak Crest "Multiple Bundle Tally", same layout as Turman's tally pages | No pack, plain table |
| olympic | Olympic "Packing Slip Tally", 3 rotated pages, length × width grid | Olympic pack: 15 packs |
| t&s | T & S Hardwoods "Bundle Tally Report", 3 bundles | No pack, plain table |
| Invoice_INV73765 | Cardin Forest Product invoice, the only input with real text (not a scan) | No pack, plain table |

- `goal/packing_list/Summit_Packing_List_30147.pdf`: Summit's own packing list
  for load 30147 (the Turman Mercer packet), digital with a text layer. The Summit
  packing-list profile (1.5.0, `base_pack` `*`) makes this layout from any bundle
  pack: on the saved 300 DPI OCR, Turman gives 15 bundles (17,410 BF), Goodfellow 17
  (Pack ID as bundle, Net as BF; 13,632 BF), Dimension 14 (Total BFT; 12,518 BF) and
  Olympic 15 (Pack No as bundle, Footage as BF; 14,115 BF, the slip's printed total).
  Oakcrest and T&S have no pack: their plain tables need **Make Summit packing
  list…** with chosen columns (after editing into one row per bundle).
- `goal/tally/28919 plist tally.pdf`: the printed bundle tally the **Bundle Tallies**
  sheet follows (page 2: `Bundle # 37471`, Species/Thickness/Grade, `Length` rows
  across width columns 3–17 with Pcs/BFT/M3, a `Total` a bundle and one grand
  `Total`). Its page 1 is that customer's own bundle list; Summit's packing-list sheet
  deliberately keeps its own columns. The file is a scan with no text layer and no
  matching input in the repo.
- Turman ground truth: invoice rows 453 pcs/2698 BF and 782 pcs/14712 BF;
  totals 1235 pcs / **17410 BF**. The packing list has 15 bundles, also 17410 BF.
- Dimension: table-aware OCR now erases its dotted row rules and colon separators,
  restoring all 14 bundles and reading the header/total fields on all 14. Printed
  P/C subtotals reconcile with Total Pieces on all 14 pages (previously 2); parsed
  grid quantities sum correctly on 6 pages (previously 0). The remaining flags are
  mostly ambiguous length marks and OCR tokens; never auto-correct them. The eraser
  leaves every other reference scan untouched. Open the Dimension pack README for
  the measured comparison and known limitations.
- `project_tmp/input/{goodfellow,dimension}_ocr.pdf` (gitignored, this repo):
  whole-page OCR copies; `testsamples.goodfellow_pdf_bytes()` uses the first.

## Current state

**Automation without a window (phase 0 of `AI_AUTOMATION_PLAN.md`; no AI yet).**
`summit-form-converter convert IN… --out DIR` extracts each PDF as Scan options would
(or opens a CSV or project), exports through the Export step's writers (xlsx, pdf, csv
zip, json, Summit packing list pdf/xlsx; `--project` adds a `.summitfc`) and writes
`<name>.report.json`: pack and match evidence, warnings, ✓-marked cells and why, open
checks, totals that do not reconcile. Exit 0 clean, 2 needs review, 1 failed. `tool NAME
--args JSON` calls one of 20 tools (`automation_tools.py`: status, read/find, checks,
cell evidence, packs, open, extract, re-read proposals, arrange pages, edit cells, rows,
columns, subtotals, make packing list, export tables, undo, export, save project);
`tools` prints their JSON schemas. Windows builds add the console twin `summit-cli.exe`
(`summit.spec`), smoke-tested by `frozen_smoke.py`; pip installs get `summit-cli`.
- A tool drives a real `MainWindow` (`automation_session.HeadlessSession`: offscreen,
  private copy of the user's settings). Every dialog goes through `prompter`, so none
  opens under automation: questions take the session's answer for their key or Esc's.
- Each changing call is one bundle-level undo step (`MainWindow.document_snapshot` /
  `install_document_snapshot`, also used for linked fills). Written cells keep their
  PDF source and get a ✓ mark plus `sheet_provenance` (moves with rows/columns, cleared
  when a person types over the cell). Changing calls are logged in `MainWindow.ai_log`,
  saved in the project. A CSV becomes a one-sheet generic bundle on the first tool edit.
- Files only inside the session's folders; inputs are never written; an existing file
  is replaced only with `overwrite` in an `--overwrite` session.
- Verified 2026-12-16: `convert` output (xlsx cells and fills, csv zip, json) equals the
  Export step's for all seven reference inputs at table-aware 300 DPI
  (`ReferenceParityTests`; CLI times 2–97 s per document).

**MCP server and page images (phase 1 of `AI_AUTOMATION_PLAN.md`).**
`summit-form-converter mcp --root DIR` (`summit-cli.exe mcp` on Windows) serves the 24
tools to agent apps over stdio; `AUTOMATION.md` has the setup for Claude Code, Claude
Desktop, Codex, Cursor, VS Code, LM Studio and MCP Inspector.
- Protocol: `mcp_server.py`, hand-written (no SDK). Legacy-era revisions only (the
  `initialize` handshake); Claude Code (≥ 2.1.292) and SDK 2.x clients probe with
  `server/discover` first, and the exact reply `-32601 "Method not found"` makes them
  fall back (a different message has broken clients). Requests run one at a time on the
  Qt thread; a reader thread queues input, and while a call waits `on_wait` answers
  pings, honours `notifications/cancelled` (no reply, and the work it started stops)
  and takes the client's replies (roots, elicitation). Progress every 3 s keeps
  clients' idle timers alive. Results: a text block (summary + JSON), then either
  `structuredContent` (≥ 2025-06-18) or image blocks (a client may show
  `structuredContent` instead of the blocks and lose the images); tools carry `readOnlyHint`,
  `destructiveHint` (export, save_project), `openWorldHint: false` and
  `anthropic/maxResultSizeChars`. Replacing a file asks through elicitation, else
  needs `--overwrite`. Client roots join `--root`.
- Jobs: `extract` and `reread_cells` wait up to the session's `call_seconds` (MCP 45,
  CLI unlimited), then return `{job: {id, state}}`; `wait_for_job` waits again,
  `cancel_job` stops it, `timeout_seconds` stops an overdue one; while a job runs only
  read tools and those two may run. Prompts a job raises are answered from the session
  until it stops (`prompter.hold`/`release`).
- `view_pages` (≤ 4 per call) shows the staged plan until it is extracted (and after
  `arrange_pages`), then the PDF the tables were read from, whose numbering cell sources
  use (`session.pages_view`); `view_region` zooms into a cell's source box (outlined, with
  neighbours) or a page box in page fractions, and returns the text layer in it.
- `--window` shows the window: prompts are automated only during calls and jobs, closing
  the window ends the session, and if the client leaves first the window stays the
  person's (`QApplication.exec()` until closed). A managed-venv relaunch on Windows runs
  as a child (`bootstrap(keep_process=True)`) so clients do not see the server exit.
- Verified 2026-12-17 with the official MCP TypeScript SDK client 2.5 (`versionNegotiation:
  'auto'`, as Claude Code connects; negotiated 2025-11-25) and MCP Inspector 2.19 CLI: all
  24 tools called on the Goodfellow scan, including a job-paced extraction, a zoomed cell,
  a re-read, an edit, an elicited overwrite and a cancelled job. Not yet run inside Claude
  Code, Claude Desktop or Codex themselves.

**Models and the agent loop (phase 2 of `AI_AUTOMATION_PLAN.md`).**
`summit-form-converter agent IN… --provider P --model M --task "…" --out DIR` lets a
language model do a task on each document unattended, through the same tools: it
writes the model's files, the `--export` outputs, a `.summitfc` with its changes
(✓-marked) or its proposals, and `<name>.report.json` (run, transcript, what still
needs a person). Exit 0 clean, 2 needs review, 1 failed.
- `llm_providers.py`: `openai` (SSE `/chat/completions`), `anthropic` (`/v1/messages`,
  `tool_use` blocks, `cache_control` breakpoints), `ollama` (`/api/chat` NDJSON with
  `options.num_ctx`) and `JsonText` for models without tool calls (tools described in
  the prompt, one JSON action a reply, one repair retry). 17 presets, `--list-models`,
  `--test` (reachable? tools? images?) remembered per model in `ai-models.json`;
  stdlib `urllib` only, `certifi` CA file when present, retries with `Retry-After`,
  cancel by closing the stream, keys from the environment, the keychain (optional
  `keyring`) or the session, scrubbed from every error.
- `llm_agent.py`: *Autopilot* applies and marks; *Ask before changes* (`--mode propose`)
  stores proposals in the project (`ai_proposals`) and changes nothing until a person
  applies one. The whole run is one bundle-level undo step; the gate asks only for the
  things that ask in every mode (replacing a file, discarding unsaved work) and refuses
  writing an input or writing outside the session's folders. Limits: steps, minutes,
  tokens and three tool errors in a row; `stop()` and `steer()` work from another thread.
  By default the model gets every page as an image with its text (`--pdf-view whole`),
  refreshed after `arrange_pages`; pages over the context budget are listed instead,
  and a model without image input falls back to text.
- A cloud provider needs `--send-to-cloud` and says what it would send first; a
  provider on this machine sends nothing away. Hard rule 2 and the README now say so.
- **Signing in instead of a key** (`OAUTH`, `SignIn`, `start_sign_in`, `access_token`):
  OAuth 2.0 with PKCE and no client secret. **Where the token lives** decides whether a
  person meets “needs an API key” again tomorrow: `store_tokens(keychain=True)` (the
  **Stay signed in** box, on by default) uses the system keychain when `keyring` is
  importable and otherwise `tokens_file()` — `ai-sign-in.json` beside `models_file()`,
  written 0600 through a temp file — because `keyring` is usually absent and a
  session-only token is lost at every restart. `find_tokens` returns the session's copy
  but reports the durable home, so the dialog never says “this session” about a sign-in
  that will outlive it. Refreshed 60 s before it runs out, back into the same place, and
  added to `Http.secrets` so it cannot reach an error. **Claude's own wiring is not
  guessable and must match a working client exactly** — client id
  `9d1c250a-…`, `https://claude.ai/oauth/authorize`, the registered code page
  `https://platform.claude.com/oauth/code/callback`, the form-encoded token endpoint
  `https://platform.claude.com/v1/oauth/token`, Claude Code's five `user:…` scopes,
  `code=true`, and `%20` (not `+`) between the scopes. Taken from xibe (MIT,
  github.com/xibe-ai/xibe); an invented loopback redirect is simply never redirected to,
  which looks like a sign-in that silently does nothing. So `OAuth.redirect_uri` set ⇒
  `listens` False ⇒ no loopback server: the person pastes the `code#state` the page
  shows (refused without its `#state`, which is the CSRF check). A signed-in request
  also carries `anthropic-beta: oauth-2025-04-20`, `?beta=true`, and
  `OAuth.system_prefix` (`CLAUDE_CODE_LINE`) as its first system block —
  Claude refuses a subscription request that does not identify itself as that client.
  CLI: `agent --sign-in/--sign-out/--signed-in [--keychain] [--paste-code]` and
  `--auth auto|key|sign-in`; GUI: the sign-in box is the first thing in AI settings (keys
  are under **Advanced**) — a drop-down of every `OAUTH` entry, **Sign in** / **Sign
  out**, and a line saying ✓ who is signed in, where it is kept and how long is left.
  The pasted code is taken by `SignInCodeDialog` (`ask_for_code`): the link in its own
  read-only box with **Copy link**, so a 400-character authorize URL cannot stretch the
  window. **ChatGPT** works too: `OAUTH['openai']` has Codex's client id, listens on
  `localhost:1455/auth/callback`, adds Codex's `authorize_extra`
  (`id_token_add_organizations`, `codex_cli_simplified_flow`, `originator=codex_cli_rs`)
  and `adapter='codex'`, so `make_provider` builds `CodexProvider` for a signed-in
  OpenAI (a key still gets `OpenAIProvider`). `_exchange` reads the e-mail and
  `chatgpt_account_id` from the id token's JWT claims (`_jwt_claims`, unchecked) into
  `account` / `account_id`; only `account_id` goes in the `chatgpt-account-id` header.
  `CodexProvider` posts to `{base}/responses` with `instructions`, `input` items,
  `store: false`, no `max_output_tokens` (the backend refuses it), and `originator`;
  `list_models` reads `/models?client_version=` (`client_version()`: `SUMMIT_CODEX_CLIENT_VERSION`
  if set, else the newer of the bundled `CODEX_CLIENT_VERSION` — 0.180.0 since 2026-12-29 — and
  `latest_codex_release()`, GitHub's latest `rust-vX.Y.Z` release, asked at most once a day and
  kept in `codex-release.json` beside `ai-models.json`; settled once per provider, and
  `tests/__init__.py` sets `SUMMIT_CODEX_RELEASES_URL` empty so no test asks GitHub). When the
  claimed version is newer than the bundled one, the catalogue is also asked for at the bundled
  version, and models only the newer client sees (or, if that fails, whose
  `minimal_client_version` is newer) are `new_models()`: the panel's List models, `--list-models`
  (stderr) and `test_connection` (`model_note`) say they may not integrate fully. It
  keeps everything but hidden and `supported_in_api: false` models, `is_default` first, then by
  `priority` (`_codex_catalogue`). **The backend drops models newer than the client version**, so
  an old pin (0.124.0) listed only the retiring gpt-5.5, which a Plus account was then refused;
  still raise the pin each release, as it is what flagged models are measured against. `code_mode_only` models are kept: every current model is one, and xibe
  sends them plain function tools. Every Codex request carries `originator` and
  `User-Agent: codex_cli_rs/<version>`; `/responses` also the conversation id as `session_id`,
  `session-id`, `thread-id` and `x-client-request-id`, as xibe (`src/provider/chatgpt/responses.cpp`)
  and codex-rs do. Built from github.com/openai/codex
  (`codex-rs/login`, `codex-api`, `models-manager/models.json`); the live backend has
  not been tried from a test. A subscription
  sign-in is the person's own: Summit never signs in by itself, and the plan's terms are
  the user's call. `tests/test_sign_in.py` (56) drives the whole flow against a loopback
  server (claude.ai itself answers 403 to anything but a browser, so the live page cannot
  be checked from a test).
- Tests (no network, no model): `test_llm_providers.py` (60) drives the adapters over a
  loopback `FakeServer` from `tests/llmfakes.py`; `test_llm_agent.py` (47) runs the loop
  against a scripted provider; `test_automation_cli.py` adds the `agent` command.
  `tools/ai_eval.py` scores real models on the reference scans against truth read off
  the printed page (fixed / broke / left, unmarked changes, tool errors, tokens, time).

**The Assistant panel (phase 3 of `AI_AUTOMATION_PLAN.md`).** An **Assistant** toggle in
the document header opens a right-hand pane (`llm_panel.AssistantPanel`, a fourth
`main_splitter` pane, built on first use) that works on every step.
- The run happens on a worker thread (`RunThread`); every call that touches the window
  goes through `Bridge.in_window` (a queued signal plus an event the agent thread waits
  on), so Qt is only ever used from the GUI thread and extraction keeps the window alive.
- The pane reads like a terminal agent (xibe) in a window: one line per message, each
  with a painted mark in a gutter on its left (`chat_motion.Glyph`: chevron for the
  person, a dot for the model that pulses while words stream in, ✓ / ✗ / ◇ for a tool,
  a ring for a note). The person's message is a tinted block with an accent bar, the
  model's reply is flat text, and a reply's Markdown is rendered (`rich_text`, Qt's own
  `QTextDocument.setMarkdown`) once it is whole; while it streams, the plain text grows
  behind a caret. Each tool call is a compact `ToolCard`: it appears with a spinner when
  the `assistant` event names the call (name plus `arguments_line`), and the matching
  `tool` event turns it into ✓, ✗ (`error`) or ◇ (proposed) with its summary, so a
  proposal card lands under its tool line. A write tool's line gives way to the
  `FileCard`; a call the run never made reads `· not run`. While a run goes, the
  `Activity` line sits under the newest line: spinner, a shimmering verb (`Thinking`,
  `Writing`, `Running <tool>`, `Stopping`), the time, the tokens (`count`) and **Esc to
  stop** (a panel-scoped Esc shortcut). The model's plan is a to-do box (✔ struck
  through, ◼ doing, ☐ to do, n/total). Every line carries **Copy** (plain text) and
  **Copy as Markdown**, faint until the pointer is on it (`faint` property). The header
  carries **New chat** and **Copy chat** and a light before the model name (green ready,
  pulsing while it works). The composer has a prompt chevron, lights its frame on focus,
  sends on Enter (Shift+Enter for a new line) and grows to eight lines. `Card.text` is
  the message; `card.body` is only how it looks.
- Motion lives in `chat_motion.py`: lines fade in (`fade_in`, the opacity effect is
  removed when done), the transcript glides to its end and stays there unless the
  person scrolled up (`Follow`), the starters come in one after another the first time
  the pane shows. Painted widgets tick only while they move. `SUMMIT_REDUCE_MOTION=1`
  or automation (`prompter.active()`) turns all motion off.
- **Guided conversion** (user intention, 2026-12-28: "I want this PDF extracted to look
  like this PDF", with the program running through it so the person sees what happens).
  Started from **File → Guided conversion…**, **Convert like an example…** on the Import
  page (`MainWindow.start_guided_conversion`), or **Guided…** / the empty state's button
  in the pane: `GuidedDialog` (PDF, example PDF/xlsx/xlsm/csv, notes, **Stop before each
  step**, a cloud note) → `AssistantPanel.start_guided`. That clears the chat, sets
  `session.example` (made a protected input at once), adds both files' folders to
  `extra_roots`, shows the `GuideBar` (heading, **Open example**, five `StepPill`s:
  spinner on the current step, ✓ done, dot skipped; a click shows the step) and asks
  `guided.task(…)` with `guided.shown(…)` as the visible message. `Agent.before_call`
  (agent thread, before each call; its wait is added back to the time limit) is
  `_before_call`: a tool in `guided.STAGE_OF_TOOL` whose stage differs from the current
  one goes to that window step (`navigation.setCurrentRow`, status-bar narration), and
  with pauses on and a stage finished it first adds a `CheckpointCard` (**Continue** /
  **Don't stop again**) and waits on `_go`; Stop sets `_go` too, and the card settles
  "Stopped.". The `view_example` tool shows the model the example (`session.example`
  or `path`): PDF pages as images with text (4 a call), workbook/CSV tables as text.
  The task tells the model that the example is layout only (every value from the PDF).
  `CLOUD_SENDS` names the example. Not yet run against a real model.
- A file the assistant writes (the `export` and `save_project` tools, and the copy saved
  before replacing an unsaved document) shows as a green `FileCard` (`cardKind="file"`,
  title `Exported · name` / `Saved project · name`) with **Open** (`filetools.open_file`),
  **Show in folder** and **Copy path**; neither opener runs under automation
  (`prompter.active()`) or for a file that is gone. The agent's `tool` event carries
  `file` for a write tool, and `_save_copy` emits a `file` event.
- **Pop out** in the panel header moves the panel into `llm_panel.AssistantWindow` (a
  child window of `MainWindow`, so it shares the theme); **Dock** puts it back.
  `MainWindow.pop_out_assistant` / `dock_assistant` store `ai/popped_out`, and
  `show_assistant` and the header toggle follow it. Closing the window unchecks the
  toggle; its geometry is kept in `ai/window_geometry`.
- *Ask before changes* shows each change as a proposal card with its dry-run preview
  (`C2: 100 → 101`), its reason and **Apply** / **Reject**; applying is one undo step, and
  the model is told what the person decided. *Autopilot* applies and marks, and the run
  summary offers **Undo run**. Proposals saved with the project (an unattended
  `agent --mode propose` run) show as cards when the panel opens.
- Messages typed while a run is going are steering; the mode switch takes effect at the
  model's next step; **Stop** ends the run, and closing the window stops and waits for it.
- The panel drives a `GuiSession`: prompts are answered from the session only while a
  tool call runs, its folders are the output folder (`Summit output` beside the document
  by default) plus the open document's own, and what asks in every mode is asked with
  `prompter` on the GUI thread.
- **Preferences → AI assistant…** (`AiSettingsDialog`) leads with **signing in** and
  nothing else: a row per `llm_providers.sign_ins()` (today **Sign in with Claude (Pro or
  Max)**), **Stay signed in on this computer** for the keychain, then the model
  (**List models**, **Test connection**), the mode, what the assistant sees and the output
  folder. API keys, the provider list, the address and the run limits live under
  **Advanced** (`advanced_button`, remembered in `ai/advanced`), closed by default — a
  regular user never meets a key. A finished sign-in picks the provider and a
  `FIRST_MODEL` when none is set, and the empty state of the pane offers the same
  sign-in. **Connect an agent app…** is under Advanced too. **Preferences → Assistant
  after extraction** is the usual Ask/Always/Never policy; it never fires under
  automation (`prompter.active()`) or for a hidden window.
- Settings live under `ai/…`; cloud consent is asked once per provider
  (`llm_providers.CLOUD_SENDS`) and remembered in `ai/consented`.
- `tests/test_llm_panel.py` (46 tests) drives all of it offscreen with a scripted
  provider, the chat bubbles, file cards, pop-out and the sign-in-first dialog included.

**Cross-host builds:** `build-linux` and `build-windows` (or the `.cmd` variants
on Windows) build their target natively or delegate to WSL or Wine. The shared
PyInstaller spec is included in the project, and `INSTALL.md` lists prerequisites.
The source tests and the frozen app's smoke run go through `build_env` (clean
settings folder; `--live-settings` to use your own), so a build neither depends on
nor changes the live session. The native Linux build produced a portable archive
and passed the bundled self-test, extraction worker and GUI smoke checks.

**Florence setup:** Preferences → Dependencies and Python runtime lists
`torch`, `transformers` and the Florence-2 model as optional local-AI items.
Source installs can install CPU PyTorch/Transformers into the managed venv.
All install types can download the pinned, SHA-256-verified
Florence-2-base checkpoint into Summit's data folder. Both actions require
confirmation; OCR still runs offline.

**Experimental Florence fallback:** Scan options → OCR fallback and Edit →
Source checks show synchronized, unchecked-by-default controls, saved in the
`florence_fallback` setting. **When checked, extraction rereads failed cells
automatically** (`tableocr.extract(fallback=...)`): table-aware OCR, including
Auto's table-aware passes, sends blank or below-70-confidence cells to Florence,
at most `FALLBACK_MAX_CELLS` (60) uncertain words per document, prioritized
document-wide (bare numbers first). Florence is a second opinion and never
overwrites Tesseract: agreement confirms a word; disagreement keeps the Tesseract
reading and adds an `ocr_alternative` review issue. Only an inked ruled cell
Tesseract read as nothing receives a flagged proposal. On error the Tesseract reading
stays and later cells are skipped. Whole-page OCRmyPDF output is not reread.
Toggling the box offers a rescan. The manual
model-folder picker belongs in Dependencies. Scan options offers **Open
Dependencies…** only when Florence is selected or enabled and setup is missing.
Manual Source checks rereads of a drawn region also use it. Tesseract reads first; blank cells and cells
with a confidence below 70 can trigger up to three local Florence attempts
per request. The preview identifies the alternative and the original Tesseract
reading; blank or failed Florence attempts retain the Tesseract result. Only
explicit acceptance changes the table. Auto extraction is unchanged.

**Summit packing-list PDF:** Company profile v1.1.0 targets the Turman Mercer
packing-list extraction pack, not the invoice. It projects bundle details and
keeps missing values explicit. Legacy saved reports are still supported.
Export also offers a separate **Export Summit packing
list…** action. It uses an edited Summit profile when present, or adapts normalized
bundle rows by field ID without requiring a supplier-specific profile. The normal
PDF export is unchanged. At 300 DPI with the explicit Turman packing-list pack,
the scan11 reference packet yielded 15 bundle rows and a one-page Summit report
with the correct 17,410 BF total. The load ID was missing and OCR split the rows
into four product groups instead of the reference's two. Auto still falls back to
generic when both Turman packs match the packet; this is not an end-to-end pass.

Scan options is a dedicated step between Organize PDF and Edit. Navigating
there does not start OCR; explicitly extract the staged plan or accept a rescan.

**Florence-2 is in the GUI as an experimental Text recognition choice**
("Florence-2 local AI (experimental, slow)"). Selecting it shows a "Local AI"
row with an amber `QLabel#experimental` notice. **Choose model folder…** lives in Dependencies
(setting `florence_model_dir`; otherwise `florenceocr.discover_model_dir()`
finds `models/Florence-2-base` beside the app or `../.models/Florence-2-base`
in the workspace, where the native checkpoint is staged, untracked). Optional
extra: `pip install .[florence]`. Not bundled in the Windows installer.
Measured on Turman p1 at 300 DPI (CPU, 4 threads, greedy decoding): **71 s**
end to end through the GUI worker path. The invoice totals line read
`1235 17410` correctly, but row 2 merged `782 14712` into `721472`, and
addresses were misspelled. Tesseract got both rows right in about 4 s per page.
Florence's checkpoint defaults to 3-beam search; the adapter forces `num_beams=1`.

During PDF OCR/extraction, keep the main window, step navigation and staged PDF previews interactive. Lock document-changing controls instead of disabling `MainWindow`. The lock spans the OCRmyPDF-to-extraction worker handoff.

The following is committed in `69d0a1e` ("work in progress"):

- Step 2 Organize PDF: multi-select, rotate left/right/180, reverse, duplex
  interleave, blank-page drop, duplicate, painted icon toolbar, a staged
  `QPdfView` preview (the same writer as save), and page sync.
- Continuing to extraction never forces a save. It writes a session working
  copy, and the plan stays "unsaved" so closing still offers to keep it.
- The workspace header reports a staged PDF and points to the next workflow step.
- `ZoomPdfView`: Ctrl+wheel zoom in both PDF panes. The Edit pane's zoom label
  updates via the `zoomChanged` signal.
- Auto scan resolution and Auto text recognition, with timeout scaling.
- Pack errors now name the unmatched rules and the likely cause (a removed page
  or a bad OCR text layer). Auto pack fallback explains itself.

**Not yet committed** (converter only; the packs repo is clean):

- The build's **clean settings** (`packaging/build.py: build_env`, `--live-settings`,
  both `build-*` wrappers, `INSTALL.md`) and the test isolation that goes with it
  (`tests/__init__.py` redirecting the two AI files, the same in `test_sign_in.py`,
  `test_llm_providers.py` and `SignInFirstTests`), plus `tests/test_build_commands.py`
  for both; this file, including **Before going public** below.
- **1.0.1** (`appinfo.__version__`, `packaging/aur/PKGBUILD`, `CHANGELOG.md`): choosing
  several tables at once in the Export step (`export_tables.py`, `ExportSelectionTests`)
  and **Help → Report a problem or request a feature…** (`bugreport.py`,
  `MainWindow.report_problem`, `MainWindow._add_report_button` — the same reporter as a
  blue button in the menu bar's top-right corner, `datastudio.add_help_menu` now returns
  its menu, `tests/test_bugreport.py`). Released 2026-12-24 (tag `v1.0.1`); no Arch
  `.pkg.tar.zst` was built for it.
- **1.0.2** (`appinfo.__version__`, `PKGBUILD`, `CHANGELOG.md`, `RELEASE_NOTES.md`):
  guided conversion, ChatGPT sign-in, the terminal-style chat, File → New, Update.
  Released 2026-12-28 (tag `v1.0.2` on `37f1b64`, published 2026-12-29 00:06 UTC) with
  the wheel, source tarball, glibc 2.44 Linux archive and Wine-built installer.
- **1.0.3** (`appinfo.__version__`, `PKGBUILD`, `version_info.txt`, `CHANGELOG.md`,
  `RELEASE_NOTES.md`, prepared 2026-12-29): the ChatGPT fix only — current Codex
  `client_version` and the whole plan catalogue, the daily GitHub Codex-release lookup and
  flagged new models. Not yet committed or tagged. `RELEASE_NOTES.md` describes 1.0.3 with
  an empty Checksums block that `release.sh` fills in the published copy. Its Downloads
  table and limitations assume a local build (Wine installer, glibc 2.44 archive), as for
  1.0.2: the tag-triggered Actions workflows have failed on every tag so far, so `--ci`
  doesn't work yet.

Content packs in `../sfp_content_packs/packs`: `turman-mercer` (invoice
summaries), `turman-mercer-packing-list` (bundles + Bundle Tallies, v1.1.0),
`dimension-bundle-tallies`, `goodfellow-tallies`, `olympic-packing-slip-tally`,
`summit-packing-list` (output profile for any bundle pack), and
`example-receiving-profile`.

## Before going public

Audit of 2026-12-22, when the owner asked what stands between this and a public
repository plus a public download. Ordered by what stops a release.

**Blockers — the history, not the working tree.** Nothing sensitive is *tracked* today
(`.gitignore` already covers `*.summitfc`, `*.xlsx`, `/*.pdf`, `project_tmp/`), but git
keeps everything that ever was:

- Real supplier documents are reachable from `--all`: `.work/dimension_ocr.pdf`,
  `.work/goodfellow_ocr.pdf`, `.work/{g300,g600,gf-1,gl,gr,orig-000}.png`,
  `Summit_Packing_List.pdf`, `summit_export.pdf/.xlsx`,
  `project_tmp/csv/goodfellow_ocr.csv`, `project_tmp/metadata.json` and `lol*.summitfc`
  (saved projects carry the extracted tables). Publishing the repository publishes
  them, which fails the `RELEASE_CHECKLIST.md` gate “do not publish customer data”.
- 57 of 223 tracked files were junk that would have shipped: `.scratch/` (55 —
  fontconfig caches, a stray venv, `pl_geom.py`), `.lc-venv/` (2, containing
  `/home/clmb` absolute paths) and `.agentty/memory.jsonl(.lock)` (this assistant's
  memory). **Done 2026-12-22:** all four working folders (`.work/` too) are in
  `.gitignore` and `git rm -r --cached .scratch .lc-venv .agentty` has unstaged them
  (59 deletions waiting to be committed; the files are still on disk).
- A secret scan over every commit (`sk-ant-`, `sk-`, `ghp_`, PEM headers) found
  nothing, and the CI workflows reference no secrets and no private host. The current
  remote is a LAN server (`192.168.12.106`); the public remote is a new decision.

**Getting rid of the history.** The decision (owner, 2026-12-22): **`master` becomes
the public branch, starting at the 1.0 release.** The old history is kept privately,
never pushed to the public remote. Run these from the checkout root, in this order.

*1. Finish the work in progress — whatever is in the tree becomes the 1.0 commit.*

```sh
git status --short
```

*2. Keep the old history: a private branch name and an off-repo bundle.*

```sh
git branch archive/pre-1.0 master
git bundle create ../summit-history-pre-1.0.bundle --all   # a copy outside the repo
```

*3. Build the public history: one commit holding the current tree.*

```sh
git checkout --orphan v1-public   # no parents; keeps the index and the files
git add -A                        # .gitignore keeps .work/ .scratch/ .lc-venv/ .agentty/ out
git commit -m "Summit Form Converter 1.0.0"
```

*4. Make it `master`, and tag the release.*

```sh
git branch -M master              # renames v1-public over the old master
git tag -a v1.0.0 -m "Summit Form Converter 1.0.0"
```

*5. Check before anything leaves the machine.* Scope the check to `master` — `--all`
still reaches `archive/pre-1.0`, which is meant to hold the documents. The only line
that may come back is `packaging/summit-form-converter.png`:

```sh
git log --oneline master          # exactly one commit
git rev-list --objects master | grep -E '\.(pdf|xlsx|summitfc|png)$'
```

*6. Private remote first* (so the old commits stay reachable on the LAN server before
`master` is replaced there):

```sh
git push origin archive/pre-1.0
git push --force origin master
```

*7. Public remote — `master` and the tag only.* `gh` (2.107 is installed) makes the
repository from this checkout and adds the remote in one step. `--source=.` means “use
the repo that is here”, `--remote=public` keeps `origin` pointing at the LAN server,
and `--push` sends **the current branch only** — so be on `master`, and never reach for
`--all` or `--mirror`, which would carry `archive/pre-1.0` with it.

```sh
gh auth login                     # once, if `gh auth status` is not already clean
git switch master

# Private first: look the repository over on the web before the world can.
gh repo create summit-form-converter --source=. --remote=public --private --push \
    --description "Turn lumber PDFs into spreadsheets: OCR, content packs, review marks"

git push public v1.0.0            # --push does not carry tags
```

When it looks right, flip it open and attach the release:

```sh
gh repo edit --visibility public --accept-visibility-change-consequences
gh release create v1.0.0 \
    dist/SummitFormConverter-1.0.0-setup.exe \
    dist/summit-form-converter-1.0.0-1-any.pkg.tar.zst \
    dist/SummitFormConverter-1.0.0-linux-x86_64-glibc2.44.tar.xz \
    dist/summit_form_converter-1.0.0-py3-none-any.whl \
    --title "Summit Form Converter 1.0.0" --notes-file RELEASE_NOTES.md
```

Without `gh` it is the same two pushes against a repository made by hand:

```sh
git remote add public git@github.com:<owner>/summit-form-converter.git
git push public master
git push public v1.0.0
```

*8. Later, once the public repository is known good,* this checkout can forget too
(irreversible; the bundle from step 2 is then the only copy):

```sh
git branch -D archive/pre-1.0
git reflog expire --expire=now --all && git gc --prune=now --aggressive
```

*Alternative — keep every commit and drop only the files* (`git-filter-repo`;
`sudo pacman -S git-filter-repo` on Artix). Every hash changes, so existing clones
must be re-cloned, and the 57 `agentty checkpoint <hex>` commits remain — which is why
the orphan route is preferred:

```sh
git filter-repo --invert-paths \
    --path .work --path project_tmp --path .scratch --path .lc-venv --path .agentty \
    --path Summit_Packing_List.pdf --path summit_export.pdf --path summit_export.xlsx \
    --path-glob '*.summitfc'

git remote add origin git@192.168.12.106:/var/git/summit-form-converter.git
git push --force --all origin    # filter-repo removes the remote on purpose
```

**Before the binaries are public.**

- **The Windows install is already “accept the licence, click Install, run”.** Python
  ships *inside* the bundle (`_internal/`, PyInstaller onedir), so nothing is
  downloaded and nothing is installed system-wide; `first_run.py` refuses `--first-run`
  for a frozen install (“this frozen install ships its own Python libraries”) and the
  self-test reports `python not managed`. Per-user by default, no administrator rights.
- **The one thing that was not automatic is OCR, and it now is.** A build made without
  `--tesseract DIR --ghostscript DIR` has no `ocr-tools/`, so a scanned PDF sends the
  person to **Preferences → Dependencies and Python runtime**, which on Windows can
  only *show* a Chocolatey command to run as administrator
  (`dependency_dialog.show_chocolatey_help`). **Done 2026-12-23:** the 1.0.0 installer
  is built with Tesseract 5.5.6 and Ghostscript 10.08.1 staged from the build's own
  Wine prefix, so it needs nothing from the user at all (bundle 425 → 646 MB, installer
  228 MB). Keep building it that way:
  `sh build-windows --tesseract "…/Tesseract-OCR" --ghostscript "…/gs10.08.1"`.
  The spec copies `build/ocr-tools` to `ocr-tools` *inside* the PyInstaller data
  directory, so the files live at `_internal/ocr-tools/…` — which is exactly where
  `dependency_manager._bundled_tool_path` looks, since `appinfo.bundle_root()` returns
  `sys._MEIPASS`. Do not “fix” one without the other. Staging the tools: the Mannheim
  mirror now 403s non-browser agents, so take Tesseract from its GitHub release
  (`tesseract-ocr/tesseract` → `tesseract-ocr-w64-setup-5.5.6.20261219.exe`, SHA-256
  `094084a2…`, the URL Microsoft's winget manifest names) and Ghostscript from
  `ArtifexSoftware/ghostpdl-downloads` (`gs10081w64.exe`); install both into
  `build/wine-prefix` with `wine <installer> /S`. Ghostscript is AGPL-3.0 (Artifex
  dual-licence) and Tesseract Apache-2.0; their licence texts ship inside the bundle
  (`doc/COPYING`, `doc/LICENSE`) and corresponding source must be available.
- The Windows installer is **unsigned**: SmartScreen will call it an unknown
  publisher. Either buy a code-signing certificate or say plainly in the README what
  the warning means and publish the SHA-256 (the build already prints it).
- A Wine-built installer must be validated on real Windows first — the build says so,
  and the checklist's native matrix requires it.
- Bundled installers must carry every bundled component's licence text and an offer of
  corresponding source (GPL/AGPL; PyMuPDF is AGPL-3.0). `packaging/release_check.py`
  already fails any application artifact containing a pack manifest — keep that gate.

**Owner decisions, not code.**

- **Claude Code's client id.** Public source will show `9d1c250a-…`, Claude's own
  `user:…` scopes and the `CLAUDE_CODE_LINE` a signed-in request must send. It is what
  makes “use your own subscription” work, and it is Anthropic's first-party client
  identity; in the open it is visible to Anthropic and to every user. Decide: keep it,
  put it behind a build flag, or ship key-only auth. (Each person's plan terms remain
  their own; the dialog already says so.)
- Supplier names (Turman, Mercer, Goodfellow, Olympic, Oakcrest) appear in 1–6 tracked
  files each as pack ids, docs and fixtures. The checklist's “confirm rights to
  supplier identifiers” gate is still open.
- `TRADEMARKS.md` covers Summit's own marks only; add a line that Claude, ChatGPT,
  OpenAI, Ollama and the rest belong to their owners and are used nominatively.
- The Claude sign-in constants come from xibe (MIT); credited in a source comment —
  decide whether `NOTICE` should carry it too.
- Still open from `LICENSE_STATUS.md`: lawyer review of the draft commercial pack
  licence, contributor terms (CLA or assignment) before accepting outside code, and
  PyMuPDF's AGPL terms for any hosted offering.

**Files a public repository is expected to have**: `CONTRIBUTING.md` and `SECURITY.md`
(how to report a vulnerability — Summit holds credentials and runs an agent with
file-writing tools, so this one matters) are still missing; `CHANGELOG.md` was added
with 1.0.1. Optionally `CODE_OF_CONDUCT.md`. The README should open with what Summit
is, its status, its licence, and that the official packs are separate and proprietary.

## Open items / plan

- **Codex client version follows GitHub (user intention, 2026-12-29).** Summit claims the
  latest Codex release without an app update, and flags models that only the newer version
  lists as possibly not integrating fully (see the ChatGPT sign-in notes). The live ChatGPT
  backend has not been tried with it; the GitHub lookup has (0.180.0).

- **Promotional website (user intention, 2026-12-29).** `../site/` is a Hugo site (no theme;
  `hugo` from that folder builds `public/`) that promotes Summit and sells the **pack-building
  service**. The existing packs are proprietary to one customer: never list, price or name them
  (or their suppliers) on the site. Prices live only in `site/data/pricing.yaml`. Owner to
  decide before launch: real prices, `baseURL`, quote-form endpoint (`params.formAction`),
  refund policy (`params.guarantee`) and the pack-licence lawyer review above.

- **LLM control of Summit (user intention, 2026-12-16; phases 0–3 done, phase 4 next).** A language
  model should drive Summit: open, extract, inspect, edit and export. It should work from an
  in-app Assistant panel, from any MCP client, and unattended from the CLI. It must support
  OpenAI/ChatGPT, Claude, Ollama and any OpenAI-compatible server. User decisions:
  - Opt-in cloud providers are allowed; hard rule 2 gets new wording when they ship.
  - Two modes: *Ask before changes* and *Autopilot*, where the AI just goes, like xibe.
  - The AI may draft content packs, with cloud models too.
  - By default the AI sees the whole PDF as page images.

  Plan and phases: `AI_AUTOMATION_PLAN.md`. Phase 0 (no AI: exporters, prompter, sessions,
  tool registry, CLI, Windows console twin), phase 1 (MCP server, page images, jobs),
  phase 2 (providers, agent loop, `agent` command, both modes, the eval harness) and
  phase 3 (the in-app Assistant panel, AI settings, cloud consent, the after-extraction
  policy) are in *Current state*; next is phase 4, pack drafting (`pack_drafts.py` and the
  `pack_draft_write` / `pack_validate` / `pack_test` / `pack_try` / `pack_install` tools,
  the last asking in both modes). Still open from earlier phases: a run inside Claude Code,
  Claude Desktop and Codex (phase 1), an eval run against a real OpenAI, Claude and local
  Ollama vision model (phase 2), and a manual *Autopilot* run with Ollama (phase 3).

- **Turman tallies as per-bundle tables (user intention).** Each bundle ID
  carries sort code (usually N/A), species, thickness, grade, inspector's
  initials, piece count and total board feet, and its own table of length ×
  width counts with each row's board feet at the end, keeping the printed
  layout. By default each bundle gets its own sheet. The content pack exposes
  an option, shown in Scan options, to write all bundles to one sheet instead.

- Done: **Turman Bundle Tallies.** On scan11 (300 DPI, Tesseract re-read on),
  all 15 tally subtables now reconcile with their printed BFT (was 5/15); the
  Packing List Bundles sheet is unchanged at 14/15. Fixes:
  - Shared OCR (`tableocr`): Tesseract TSV is parsed with `QUOTE_NONE`, so an
    inch mark (`9"`) no longer swallowed the rest of a region; overlapping strip
    reads are deduplicated (`_dedupe_overlapping`), which garbled labels.
  - Subtables (`supplemental_tallies`): each block is laid out from its own
    data rows (length, grade and BF columns, width columns from the header or,
    when garbled, from clustered data cells), so a bad header no longer drops
    the block; cells OCR read a few points off their row are merged back;
    `ID'`-style separators still capture the bundle ID; every block is checked
    against its printed Pieces/BFT, and rows clear per-cell doubts only when
    both totals reconcile. Remaining flags are genuine width/count misreads.

- Done: **Bundle Tallies cells pointed at the PDF spot of the cell above them.** A tally
  sheet's first row (the first bundle's Bundle ID line) is the table header, but
  `packengine.tally_sheets` listed that row's sources first, so `sources[sheet][r]`
  belonged to the row above table row r: selecting a cell outlined the wrong spot, scan
  ✓ marks and Source checks landed one row low (on blank spacers too) and clicking the
  PDF picked the row below. Sources are now one row per body row like every sheet's
  (`tally_body_sources`; the Bundle ID label's own issues move to the first detail
  row), and new bundles carry `tally_sources_aligned`. `gui._realign_tally_sources`
  fixes projects saved before, once, in `load_project`: a scan ✓ mark moves with its
  source, a mark the user set or cleared stays on its cell, and Source checks decision
  ids (`sheet:row:column:message`) move to the new row. Tests: `test_tally_sources`.

- Done: **Export step → Highlight cells marked ✓ to double-check in Excel and PDF**
  (setting `export_highlight_checks`, on by default, remembered across documents).
  Unticked, `_write_excel`/`_write_pdf` shade no ✓ cell; the marks stay in the
  document, in Edit and in projects. CSV and JSON never shade. It is a
  `workspace_widgets.TickBox`: under the dark style sheet Fusion draws an unticked
  `QCheckBox` with no visible box (contrast 5 vs 98), the same bug `TickBoxDelegate`
  fixed for item views. The other `QCheckBox`es (Scan options toggles, Edit's ✓ box,
  Find bar, subtotal dialog, Source checks fallback) still have it; switching them to
  `TickBox` is a one-word change each. Tests: `test_export_highlight`.

- Done: **Preferences → Enable Experimental Scanning (Florence 2)** is off by
  default (`experimental_florence`). While off, Florence recognition, OCR fallback,
  Source checks fallback and **Run Florence on Selected** are hidden and ignored;
  turning it off moves a Florence selection to table-aware OCR and clears fallback.

- Done: **Re-read problem cells with Tesseract** is on by default in Scan
  options. Before pack parsing, uncertain table-OCR words are reread from tight
  crops (`tableocr._tesseract_reread`); readings replace the original only when
  confident, single-token and compatible. On scan11 at 300 DPI this improved
  bundle IDs/board feet from 13/15 to 14/15, corrected `2008008` to `2009008`,
  and added about 50 seconds. **Run Florence on Selected** is beside the
  Tesseract button and uses the same review-before-apply flow.

- Done: the **Update linked cells** prompt no longer counts the edited
  record's own copy on a company-profile sheet (sources carrying
  `profile_rule`, e.g. **Summit Packing List**) as an "other" cell. That copy
  follows the edit silently, in the same undo step (`linked_cells.mirrors`,
  `MainWindow._write_linked`); the prompt and button appear only when genuinely
  different cells share the printed value.

- Done: the Summit AI chat panel is removed from master and archived on branch
  `archive/summit-ai-assistant` (commit `3b5b8b8`; the uncommitted work since
  is not on it). `ai_assistant.py` stays because **Auto clean** and the field
  map use its rules. **Run Tesseract on Selected** replaces the Show assistant
  button: it re-OCRs each selected cell's recorded PDF location
  (`guidedocr.reread_cells`) in a worker and applies differences only after
  confirmation. On an extraction it writes accepted values into the bundle and
  redraws the sheet (`_apply_reocr`), so every other cell keeps its PDF link and
  ✓ mark; the accepted cell keeps its location, loses its warning
  (`corrected_by_user`) and its mark, and records `reocr_previous`. Undo restores the whole
  bundle, marks included. Never apply edits to an extraction via `set_rows`:
  it rebuilds plain items and drops each cell's source data.
- **Scan flags are ✓ double-check marks.** `gui._mark_scan_checks` runs once per
  bundle in `_set_extraction`: every cell `guidedocr.scan_flags` flags (review
  notes, or OCR confidence < 70 — the Review panel's rule) is set in
  `sheet_rechecks`, and `scan_checks_marked` records that it ran, so a mark the user
  unticked stays clear on reload and project reopen. The marks are the only
  highlight (yellow `FDE68A`; the old amber `#594316` is gone) and the only thing
  exports shade, unless Export → Highlight cells marked ✓ is unticked. The
  packing-list report ticks a data-row cell when the Bundle Data
  value it shows as read is flagged (not Count 1, M³ or totals). Review-panel
  decisions do not clear marks yet.

- **Florence fallback accuracy follow-up.** Fixed: whole 700 px strips were sent
  and replaced; Florence overwrote good values (e.g. `14712` became `1472`), and
  per-page ranking spent the budget on invoice text. Measured on scan11 (300 DPI,
  Turman packing-list pack): Tesseract alone and Tesseract with the fallback both
  match 13 of 15 bundle IDs and board-feet values, with no regression. Florence
  correctly proposed `2009008` and `2009015` for misread IDs `2008008` and
  `2008015`, but these remain review alternatives. Next: show alternatives in
  Source checks as one-click choices and measure on more scans before allowing
  automatic acceptance.



- Validate `build-windows` on native Windows and under Wine, and `build-linux`
  on Windows via WSL. The native Linux route is smoke-tested. Wine prefix
  creation was blocked by the sandbox (`wineserver: bind: Permission denied`).

- Verify the new optional Florence setup actions in a real managed-venv run:
  install CPU PyTorch/Transformers, download the pinned checkpoint, restart,
  then run Source checks fallback. Packaged builds can check but not install
  these Python libraries; ship or document Florence for those builds separately.

### Content-pack-driven editing and exports (implemented)

- Extraction sheet schemas may declare `role: main` or `role: extra`; records default
  to main, detail/raw sheets to extra. A profile may set its output `sheet_role` and a
  validated data-only `style` palette. Main sheets are ordered first and visibly
  marked in the Edit sheet selector. `Raw extraction` is always the last sheet, for
  every pack and profile (`packengine.apply_profile` and `gui._ordered_sheet_names`,
  which also reorders projects saved before this rule on open and sets the default
  export order).
- Summit packing-list v1.2 materializes the editable main report table (Count, Bundle #,
  Thickness, Species, Grade, Status, BF, M³, Length(s), groups, subtotals and total).
  v1.3 sets the profile's `group_heading: blank`: each product group starts after an
  empty `blank` spacer row instead of a title row. Spacers end a group like headings
  (not in subtotal ranges, so formulas stay `=SUM(G6:G9)`); typing into one makes it
  `data` (`subtotals.promote_spacers`, from `_table_edited` and `remap_sheet`).
  Original projected bundle rows remain in the `Bundle Data` extra sheet. Subtotal and
  total cells are live Excel formulas (`sheet_formulas`; the ones Summit wrote are
  recorded in `sheet_auto_formulas` and rebuilt from the row types after rows move,
  unless the user typed over them). Every row/column edit passes origins to
  `MainWindow.commit_sheet_change`, which uses `sheet_remap` to move sources, marks,
  row types and formulas with their cells and shift references like Excel (#REF! when
  a referenced cell is deleted). Excel exports the formulas; other exports the values.
- Whole rows picked by their row numbers (or Shift+Space) cut/copy/paste like whole
  columns: Cut takes them out, Paste inserts them above the selection (or fills empty
  rows), carrying row types, sources, marks and formulas (`sheet_remap.rows_payload` /
  `install_rows`). Paste right after Cut is one Excel-style move from the pre-cut state
  (`SpreadsheetController._move_cut_rows`). A cell range that merely spans every column
  stays a cell copy. Group, subtotal and total rows never take part in linked fills.
- Setting colours/roles on table items fires `itemChanged`; `_table_edited` ignores it
  when the text matches `rows`. Without that, redrawing a 100-row sheet made thousands
  of whole-sheet undo snapshots and every edit took tens of seconds.
- Edit includes a copyable Reference viewer beside the table. It displays A1-style
  cross-sheet references and source PDF page/rectangle syntax, and selecting a source-
  linked cell navigates to the first available PDF rectangle.
- Exports write the tables ticked under **Tables to export**, in its order (all, in
  role order, by default): Excel a sheet each; PDF a section each; CSV a ZIP of
  per-sheet CSV files plus a role/style manifest; JSON the bundle's metadata with the
  per-sheet entries of those tables (`export_tables.subset`). Project saves keep every
  sheet. Standard exports do not reshape edited data.
- Profile selectors migrate a stale saved `id@version` to the latest installed version
  of that same ID if the exact pinned version is unavailable. Install the v1.4 Summit
  pack for the any-pack packing list, main-table layout and theme.
- Done: **bundle tallies as a main sheet** (user request; profile 1.5.0). The
  packing-list sheet is unchanged — Count, Bundle #, Thickness, Species, Grade, Status,
  BF, M³, Length(s) with its product groups, subtotals and TOTAL, exactly as before.
  **Reshaping it to the goal document's four columns was tried and reverted: the sheet
  was already right.** What is new is a second main sheet, **Bundle Tallies**
  (`profile.tally_sheet`,
  `packinglist.make_tally_table`), prints one block a bundle from the base pack's own
  tally sheets: ID, Species/Thickness/Grade, a row a length across width columns 3–17
  (plus any nominal width 3–30 a source read), Pcs/BFT/M3, a `Total` a bundle from what
  it prints, and one grand `Total`; blocks follow the list's order. Widths the scan could
  not read keep their counts in `Counts as printed`, a Grade ID column is never counted,
  and a block that does not reconcile is ticked ✓. No tally detail, no sheet. A base sheet
  of that name moves to `Tally Data` and is restored by `remove_profile`. A wide grid
  prints with narrow count columns and 6 pt type (`exporters.report_html`), so ~20
  columns still fit the page. **Every value carries the `Tally Data` cell it came from
  with that cell's page and box** (`sheet_references` + `sources`), so selecting it
  outlines the spot on the PDF: a count its own cell, Pcs the cells it added up (or the
  printed Pcs), M3 the board feet beside it, a bundle's Total the Pieces/Total BF its
  label line prints, and the kept counts every cell they list. A combined tally sheet
  keeps its first bundle's label on its heading row, which has no per-cell source, so
  that one cell carries the page the block prints and no box. Tests:
  `test_bundle_tallies.py` (`test_every_value_on_the_sheet_can_be_found_on_the_page`).
- Done: **Summit packing list from any pack.** The profile's `base_pack` is `*`
  (capability `any-base-pack`, bundle packing-list profiles only). `apply_profile`
  reads a pack's primary sheet by the canonical bundle field IDs, a generic `Data`
  sheet by exact headings (`packinglist.HEADING_NAMES`; duplicates are left to the
  user), or explicit `sheet`/`columns` from the dialog. Rows read that way skip blank,
  repeated-heading, typed-total and printed Total/Subtotal rows (mapped cells only;
  a row with a bundle ID is always kept). It validates before mutating, notes every
  column used, carries the source sheet's ✓ marks to Bundle Data (the report then
  ticks from those marks, not the scan's flags) and omits Length(s) without a
  `lengths` field. Packs gained canonical IDs: Dimension `bundle_id` (1.5.0);
  Goodfellow `bundle_id` = Pack ID, `board_feet` = Net (1.1.0, labels unchanged);
  example receiving profile 1.1.0 follows. An any-pack profile never blocks
  extraction; with Auto it picks the single matching pack that has bundle rows.
  Unverified: whether Summit wants Goodfellow's Net or Gross as BF (Net chosen as the
  measured footage, matching Dimension's BFT over its Adj.BFT).
- Done: **Olympic pack** (`olympic-packing-slip-tally` 1.0.0, user request) on a new
  generic engine capability, `grid-total-columns` (PACK_FORMAT.md): per-row total
  columns right of a quantity grid (Olympic's Pieces/Footage; T&S's Pcs/Ftg and
  Oakcrest's Bft have the same shape), the unlabeled totals row beneath, `grid`-scope
  fields read from that row, strict thousands (`1,055`) in totals, and `rounded`
  columns (Olympic rounds each footage row and the total separately, e.g. 262.5→263
  and 792.5→793 against 1,055.0→1,055). Code: `packengine._total_column_grid`,
  `contentpacks._validate_total_columns`, tests `test_total_columns.py`. On the saved
  300 DPI scan and a fresh OCR through `PDFToTable` (Auto): 15/15 packs with every
  Pack No, Pieces and Footage right, 14,115 BF in total (the slip's printed total);
  7 clean, 8 flagged for genuine OCR faults in their grids (row pieces 172→`2`,
  164→`1647`, 15→`16`; garbled width headings `¢"`/`&`; a row OCR split in two).
  Auto picks only this pack; the Summit profile makes one 4/4 Hard Maple group.
  Line tolerance 3–4 is the stable band on this scan (2 or ≥5 lose packs, always
  flagged). Not checked: the slip's closing `Totals N Packs` line, and descriptions
  of packs after a mid-page order-line change (that pack is flagged instead).
- Done: **Choose and order the exported tables** (user request). Export step card
  **Tables to export** (`export_tables.ExportTablesPanel`): tick boxes, drag (a row
  move), **Move up/Move down** (Alt+Up/Alt+Down, scoped to the panel) and **Reset**.
  The choice is `MainWindow._export_table_choice`: `None` = every table in the Edit
  selector order, else `{'order', 'skip'}` by sheet name; `export_tables.plan()` puts
  tables it doesn't know (a new packing list, a rescan's sheets) ticked at their Edit
  place and drops gone ones. Saved in project state `export_tables`, kept through
  rescans and failed imports, reset by `_reset_document_data` (new PDF/CSV). Making
  or remaking a packing list unticks nothing and re-ticks that list. All writers take
  `(bundle, names)` from `MainWindow._export_selection()`; with nothing ticked,
  Export explains instead of opening a file picker. Unticked item-view check boxes
  were invisible in the dark theme; `workspace_widgets.TickBoxDelegate` now paints
  them here and in the Subtotal dialog. Tests: `test_export_tables.py`. Also fixed:
  `pyproject.toml` `py-modules` lacked `pdforganizer`, `sheet_remap` and `subtotals`
  (imported by `gui`), so a wheel-installed app could not start.
- Done: **Clean repository root** (user request: only the scripts a person runs stay
  at the root). Modules moved to `src/`, tests to `tests/`, `release_check.py` to
  `packaging/`; see *Repository layout*. Every build path, the PyInstaller spec,
  source tarball/ZIP, release check and CI now use that layout (verified: `discover`
  624 tests; a wheel and a source tarball both pass `release_check`; `./run.sh` starts
  the app). Removed committed export outputs (`Summit_Packing_List.pdf`,
  `summit_export.pdf/.xlsx`), the empty `tablemap.py` and the tracked `egg-info`;
  root `*.pdf`/`*.csv`/`*.zip` exports and `*.egg-info/` are now ignored. `run.sh` is
  executable. Fixed a `discover`-only crash: `test_datastudio` leaked a global
  `QDialog.exec` patch.
1. **Two Turman packs collide on a combined packet (regression).** With both
   installed, Auto pack selection on the full 4-page scan finds two matches
   and falls back to **generic** extraction, unless the Summit packing-list
   profile is chosen (Auto then uses the packing-list pack, the one with bundle
   rows). Workarounds: pick a pack
   explicitly, or split pages in step 2. The real fix needs a design decision
   from the user: multi-pack extraction per page, or page routing.
2. **Bundle Tallies quality.** Fixed for scan11 under table-aware OCR (see the
   Done item above); whole-page OCR remains weaker. The bundle sheet still reads
   `2009015` as `2008015`, so that tally is flagged as unmatched until the ID is
   corrected (Run Tesseract on Selected fixes it).
3. **Florence-2 (experimental, in the GUI; less accurate than Tesseract so far).**
   Native checkpoint `florence-community/Florence-2-base` (MIT, 463 MB), loaded
   with `transformers` ≥ 4.57 without `trust_remote_code`; CPU needs MKLDNN off.
   Florence returns region lines, not words, and has no calibrated confidence.
   Next: benchmark the implemented Source checks fallback on flagged crops
   against the printed source (accuracy and latency) before considering broader
   use. Do not include Florence in extraction Auto without measured gains.
   `tools/benchmark_ocr.py` compares engines on the same pages.
4. **MarkItDown: rejected for extraction.** It has no local OCR for scans and
   it discards word coordinates, which packs and provenance depend on.
5. At 350 DPI one OCR run raised `Word text must be at most 4096 characters`.
   Table OCR can emit a pathological "word"; this is uninvestigated.
6. Noise: the pytest-asyncio loop-scope warning, and the `fitz` deprecation
   warning (code falls back to `import fitz`; prefer `import pymupdf`).
7. **Bug hunt (paused at the user's request).** Five parallel reviewer subagents
   (spreadsheet engine; gui formulas/undo/exports/projects; content packs;
   PDF/OCR pipeline; app shell/install/sessions) hit the API rate limit before
   reporting, and the reviewer agent type then failed with a model 404; resume
   with at most two subagents at a time. Found so far, all fixed with the ✓-mark
   change: PDF export shaded the row *below* a marked cell (`_write_pdf` passed
   `row_index + 1`); exports kept shading a scan-flagged cell after it was
   unticked or retyped (`_cell_needs_recheck` fell back to `issues`). Suspected,
   not verified: editing a bundle's BF on the packing-list report leaves that
   row's M³ (a typed value, not a formula) and the M³ subtotals stale.
