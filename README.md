# Summit Form Converter

A cross-platform desktop app for turning PDF tables and CSV files into clean,
editable data and polished exports. OCR and extraction always run on your
computer, and your documents are never uploaded. A language model only sees a
document if you choose one: a model on your machine (Ollama, LM Studio and the
like) sends nothing anywhere, and a cloud model receives the pages and tables
only after you pick it and agree to what it is sent.

## Workflow

Steps (sidebar, or **Alt+1…Alt+5**): 1 Import · 2 Organize PDF · 3 Scan options · 4 Edit · 5 Export.
Opening a PDF stages it for preview on **Import**. Arrange its pages in **Organize PDF**,
then choose settings in **Scan options** and click **Extract data**. CSV imports open
**Edit** directly. If a source PDF is linked, open **Source checks**
from the Edit toolbar to compare or repair flagged values without leaving the table.

On **Export**, **Tables to export** lists every table, ticked, in the order the Edit
step's sheet selector shows them. Untick a table to leave it out; drag tables, or select
one and use **Move up / Move down** (**Alt+Up / Alt+Down**), to change their order.
Excel sheets, CSV files, JSON tables and PDF sections all follow the list, and **Reset**
goes back to every table in the Edit order. The choice is saved with the project; a new
document starts again from the Edit order. Leaving tables out never changes the document.
Excel and PDF exports shade the cells marked **✓** to double-check in yellow; untick
**Highlight cells marked ✓ to double-check in Excel and PDF** to export them unshaded.
Summit remembers that choice; the marks themselves stay in the document and in Edit.

### Organize PDF (step 2)

Scans rarely arrive in the right shape, so step 2 stages page edits before any
extraction runs. Input files are never modified: the step builds a plan and
writes a **new** PDF, and it refuses to overwrite an existing file or any of its
own inputs.

Every page action lives on the **Page tools** bar at the top of the step, grouped
by what it does and themed with the rest of the app. Actions apply to the whole
selection (click, shift-click, ctrl-click, or **Ctrl+A**), each one is undoable,
and anything that cannot apply greys out — **Move up** on the first page,
**Interleave** on an odd page count, **Remove** when it would empty the plan:

- **Append PDFs… / Insert PDFs before…** — splice several scans into one document.
- **Duplicate pages** (**Ctrl+Shift+D**) **/ Remove pages** (**Delete**) — copy or
  drop the selected pages.
- **Drop blank pages…** — finds the empty backs of single-sided sheets by ink
  coverage (not by text layer, so it works on images) and asks before removing
  them.
- **Move up / Move down** (**Alt+Up / Alt+Down**) — shift the selected run,
  keeping its internal order.
- **Reverse order** — reverses the selection, or the whole document when a single
  page is picked. Fixes a feeder that delivered the stack face-down.
- **Interleave halves** — zips the first half with the second half, rebuilding a
  duplex document scanned as fronts, then backs. If the back pass came out
  upside down, select it and **Reverse order** first.
- **Rotate left / Rotate right / Flip 180°** (**Ctrl+Left / Ctrl+Right /
  Ctrl+Down**) — straighten sideways pages.
- **Undo** (**Ctrl+Z**) — steps back through the page edits.
- **Fit width / Zoom out / Zoom in** (**Ctrl+0 / Ctrl+- / Ctrl++**) — scale the
  preview.

The preview beside the page list is a real PDF viewer, the same one the Edit step
uses: **Ctrl+scroll** zooms about the pointer, a plain scroll moves through the
pages, and selecting a page in the list scrolls the preview to it. What it shows
is the staged document itself — written by the same code that saves it — so
rotations and splices appear exactly as they will land in the file. The bar's
right-hand readout tracks the page and zoom.

The two labelled actions at the end of the bar commit the work. **Continue to
extraction** moves straight on to step 3 — it never asks where to save, because
Summit extracts from its own working copy of the organized pages, and a saved
project embeds that copy verbatim. **Save new copy…** is there for when you want
the organized PDF as a file of your own; it writes a new PDF and never touches an
input. Until you use it the page edits count as unsaved, so closing Summit still
offers to keep them.

The page shortcuts above are scoped to this step, so
they never shadow the app's own keys (**Ctrl+S** still saves the project).

Field mapping is optional: open **Field mapping (optional)** at the bottom of Edit
to inspect how Summit interprets each column.

The document header stays visible across all steps, showing the current file,
active sheet, project save state, source-review status, and a suggested next action.
An imported file is not described as a saved project until you save a project.

Extraction pack, company profile, text recognition, and scan resolution live on
**Scan options**. Changing a setting doesn't start extraction or replace the table.
Use **Extract data** for a staged PDF or accept a rescan offer for an extracted PDF.
CSV imports do not use OCR.

In Edit, select cells and click **Run Tesseract on Selected** to re-read them from
their recorded location on the source PDF. If **Preferences → Enable Experimental
Scanning (Florence 2)** is checked, **Run Florence on Selected** does the
same with the experimental local Florence-2 model; it is slower and can misread
characters. Summit lists each cell the chosen reader reads differently and changes
nothing until you choose **Yes**; **Undo** reverts it.
By default, **Scan options → OCR fallback → Re-read problem cells with Tesseract**
also re-reads uncertain words automatically after the scan. A confident new
reading replaces the original; uncertain readings stay flagged for review.
Cells typed by hand or imported from CSV have no PDF location and are skipped.

## Source checks in Edit (guided OCR)

If several unreadable Length or Width cells come from the same printed heading,
correct one in Edit (for example, type `15'` in a Length cell). With that cell
selected, click **Fill linked cells…** to preview and fill the remaining unreadable
cells. Summit stores the numeric value, leaves other populated cells alone, and
preserves the original OCR. Undo the fill from **Source checks**.

Flags that share one cause are one item. When a tally's grid headings could not be
read, every value in that grid is flagged; Review shows this as a single **Grid layout**
check for that tally (its related grid warnings are listed under *Also covers*). The
same flag on the same value for several tallies on a page (for example a blank PO, or
one grade read ambiguously) is also a single item listing the affected rows. On the
sample Goodfellow PDF this turns 518 flags into 21 checks. Projects saved before this
change keep their decisions: a merged item counts as decided if every flag it replaces
was decided.

Review shows progress ("4 of 12 decided") and gives every flagged item one plain
status: **To check**, **Confirmed by you**, **Fixed**, or **Kept original**. When every
item has a decision, you can hide the panel; the banner still reminds you that automated checks
cannot prove every value is right. Drawing tools appear only when the selected issue
is an area or you open **Fix on the PDF**.

With Source checks open: **F8** next issue · **Shift+F8** previous ·
**Ctrl+Alt+Enter** confirm value · **Alt+Backspace** undo the last review decision
(confirmations included; decisions never change cell values).

Review source lists extraction issues as a to‑do queue (missing value, totals do
not add up, hard to read, unclear value, document warnings) with the source PDF
open on the right. Neither a digital text layer nor high confidence proves that
extraction is complete, so the step also explains this when the list is empty.

1. Press **Next issue →** (or click an item). Its table cell is selected and its
   original region is highlighted in the PDF. The details panel says what it is
   and what to do. If the value is right, press **Confirm — matches the PDF**
   (a manual review decision, not a validation claim).
2. To fix a value, use **Fix it on the PDF**: **Draw text area**, **Draw table**
   or **Ignore area**, then drag on a single page. Reverse drags work; geometry is
   stored in displayed/rotated PDF points. Ignored areas are skipped the next time
   the PDF is extracted.
3. Table guide (shown for tables): choose whether the first/last row is a header or
   totals; select a table area and Shift‑click the PDF to add/remove a row line,
   Ctrl‑click for a column line. **Advanced** (collapsed) holds header/totals
   drawing modes and exact separators typed before drawing, e.g.
   `rows 100,150; columns 80,200` (absolute PDF points).
4. Select the destination cell, then **Re-read into selected cell**. This always
   renders the original region. While it runs the only action is **Stop reading**.
   After enabling **Preferences → Enable Experimental Scanning (Florence 2)**,
   **Use Florence-2 as fallback (experimental)** appears under **OCR fallback**
   in **Scan options**, or use the same checkbox in **Edit → Source checks**.
   This setting is off by default. When on, **extraction rereads failed cells
   automatically**: after Tesseract reads a scanned table, Florence gives a second
   opinion on up to 60 uncertain words per document, numbers first. When both
   engines agree, the value is confirmed. When they disagree, Summit keeps
   Tesseract's reading and shows both in Source checks. Re-reading a drawn region here uses it too:
   Tesseract runs first; Florence tries at most three blank or low-confidence
   cells per request. The preview labels Florence proposals and shows the
   Tesseract reading for comparison. Nothing is applied until you accept it.
   If Florence needs setup, Scan options shows **Open Dependencies…**. Use
   **Preferences → Dependencies and Python runtime** to select an existing
   checkpoint with **Choose model folder…**, or to check the optional
   PyTorch, Transformers and model rows. Source installs can install the CPU
   libraries into Summit's managed venv; then apply the venv and restart. Every
   install type can download the pinned model after confirmation. Whole-page
   OCRmyPDF output is not reread; turning the box on or off offers a rescan.
5. Compare the preview, then **Use this result** or **Keep original**. Acceptance
   replaces only the bounded cell patch; it never appends rows. Edits since
   extraction or while OCR runs cause an explicit conflict rather than overwrite.
6. **Undo last fix** restores the accepted patch if its sheet and contents have not
   changed. Normal table undo also records acceptance. **Check again** rebuilds
   the list from the current extraction.

The worker owns its own PDF handle; GUI objects stay on the GUI thread. Editing
remains enabled. Cancel interrupts bounded Tesseract subprocesses; close waits
for cancellation to finish. Limits: 90 seconds/request, 15 seconds/call, 100 cells,
40 million rendered pixels. Project archives persist regions, review decisions,
manual-edit baseline and a SHA-256 document identity; mismatched PDFs discard
stale guidance. Preview results and undo history are session-only.

Limitations: ignored regions are review annotations and are excluded from targeted
retry, not from the existing whole-document extractor. Header/totals role editing,
interactive separator handles, automatic semantic matching/insertion of recovered
rows, and live regeneration of findings after arbitrary structural table edits
are not implemented. Redraw to change geometry. Sparse-layer detection is a
heuristic and may warn on legitimate mixed-content pages or miss dense partial
layers. Review is necessary even when no finding is present. No network service
or customer PDF fixture is used.

## Opt-in table-aware OCR

Install `pip install -e '.[table-ocr]'` and the system `tesseract-ocr` executable
(with English language data). **Text recognition** defaults to **Auto — compare
both, keep best**: neither mode wins in general, so Summit runs both and keeps
the better result. Whole-page OCR (OCRmyPDF) preserves an existing text layer and
reads prose well; table-aware OCR re-renders the page and can recover ruled
tables the other flattens. Pick a single mode to extract with only that one.
Digital PDF text is never re-OCRed. Mode and scan-resolution selection persist,
and a mode chosen before this option existed keeps the meaning it had.

Under Auto the whole-page pass OCRs to a temporary copy inside the extraction
worker, so nothing is written next to the source file. Masked ignore-regions
always force table-aware OCR regardless of mode: a text layer beneath a white box
is never trusted.

**Scan resolution** defaults to **Auto — compare all, keep best** and applies to
the table-aware pass. OCR accuracy is
not monotonic in DPI: on a given scan 300 may read a table that 350 drops a row
from and 400 fails to recognize at all, and which one wins cannot be predicted
from the file. Auto therefore runs the extraction at every supported resolution
and keeps the result that a content pack recognizes with its printed totals
reconciled, preferring fewer review flags and then the cheaper resolution on a
tie. A resolution that fails outright is recorded as evidence rather than
aborting the import, and identical failures are reported once rather than per
attempt. The chosen mode and resolution and the full comparison appear in the
extraction warnings.

Both comparisons cost one OCR pass each, so the worker's OCR time budget scales
with the number of passes (whole-page plus one per resolution). Choosing a fixed
mode and a fixed resolution extracts exactly once. Scan resolution is disabled
when Whole-page OCR is selected on its own, since OCRmyPDF chooses its own.

CLI: `summit-table-ocr original.pdf --dpi 350 --pack auto --output result.csv`.
Use `--remember` to persist DPI; `--pack generic` bypasses company rules.
The CLI always opts in; the usual application defaults are unchanged.

This mode renders the original at 350 DPI by default, uses Tesseract orientation
and OpenCV line-based deskew, detects local ruled grids using adaptive contrast
and short-gap repair, and requires four supported sides on every detected cell.
Unruled documents fall back to small horizontal regions. Repeated text anchors
on at least three rows/columns are annotated (`aligned_row`, `aligned_column`),
not converted to invented cells: missing entries, wrapped text and header roles
cannot be resolved from alignment alone. Unknown/header cells never get a digit whitelist; numeric roles are
assigned only after confident numeric recognition. Empty cells remain empty,
not zero. Recognized text, confidence and inverse-transformed original displayed
PDF-point boxes are retained in the output bundle's `ocr_pages`; these same boxes
feed pack geometry. OCR roles are advisory, not validated business data.

Resource defaults (`tableocr.Options`): 40 million rendered pixels/page,
200 million/document, 600 OCR calls, 100 pages, 20 seconds/call and 180 seconds
per OCR document. Exceeding a limit errors instead of silently truncating.
Library callers can supply a cancellation callback; GUI worker interruption is
checked while waiting for extraction. Temporary region images are deleted by
the OCR runner on normal/error/cancellation paths. A forcibly killed process can
leave its temporary directory; no images are deliberately persisted.

Dimension scan verification (local 14-page scan, 300-DPI table-aware OCR):
all 14 bundles are now recognized; the extractor reads every header, printed total,
and average-length field, and the printed P/C subtotals reconcile with Total
Pieces on 14/14 pages (up from 2/14 with whole-page OCR). Table-aware OCR still
uses **region fallback**: there are no continuous ruled cells. The form uses rows of periods and columns
of colon separators instead of conventional ruled lines. Before recognition,
Summit erases only long, regularly spaced dot/colon runs found together as a
complete typed table; isolated punctuation, decimal points, quotes, and all
other reference scans are untouched. This also stops cut-off OCR readings at
horizontal strip edges winning over complete words from the overlapping strip.

The cleanup and looser label-colon recognition produce 14 bundle records where
1.3 table-aware OCR recognized only page 1. All bundles still need review: grid
quantities sum to the total piece count on 6/14 pages; unreadable length/width
marks, fragmented labels and suspicious tokens remain flagged, never guessed or
repaired. P/C reconciliation preserves the printed per-length piece totals, but
is not proof that each dimension/value cell is correct. Auto compares this result
with whole-page OCR and keeps table-aware here: both produce 14 records with
reconciled totals, but table-aware leaves 60 primary-sheet review notes versus
83. Synthetic fixtures cover colonless labels, ambiguous total values, dotted rows
versus punctuation, overlap-edge OCR and sparse grid normalization. No customer
PDF or OCR output is copied into a fixture; no accuracy or full-document
correctness is claimed.

## Install

End-user installation instructions are in [INSTALL.md](INSTALL.md): Windows Setup,
AUR as the primary Arch route, and a per-user portable installer for other Linux
distributions. Public downloads/AUR publication still require owner-hosted release
URLs; no package has been uploaded on your behalf.

## Development from source

Requires Python 3.10 or newer. These instructions are for contributors, not the
bundled Windows/Linux installer.

### Repository layout

The checkout root holds only what you run: `run.sh` (Linux) or `run.bat` (Windows)
starts Summit from source, and `build-linux`/`build-windows` (`.cmd` on Windows)
build the installers. Maintainers make a GitHub release with `./release.sh`
(`release.bat` on Windows; `--dry-run` first, `--help` for the options). Everything
else lives in folders:

- `src/`: the application (`main.py` is the entry point)
- `tests/`: the test suite; from the root run `python -m unittest discover -q`, or one
  module with `python -m unittest tests.test_export_tables`
- `packaging/`: build, installer and release tooling, including `release_check.py`
- `tools/`: developer utilities

### Windows

```powershell
py -3 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python src\main.py
```

`run.bat` is for running from source. If Python is missing, it explains the setup
steps and offers to open the official Windows Python downloads page. For a
customer installation, use the [Windows Setup executable](INSTALL.md#windows-1011-x64)
instead; it bundles Python and the application libraries.

### Artix / Arch Linux

The primary end-user route is the `summit-form-converter` AUR package once the
maintainer has published it with a real source URL and checksum:

```sh
yay -S summit-form-converter
```

The recipe is in `packaging/aur/PKGBUILD`; maintainer preparation and publication
steps are in `packaging/aur/README.md`. It uses distro Python/Qt libraries,
including `python-pyqt6-pdf`, and builds an actual `.pkg.tar.zst` plus desktop
entry. It does not create a pip venv or run a pip installer inside makepkg.
`python-pdfplumber` and its dependencies come from the AUR; Camelot is optional.
A locally obtained package can be installed with `sudo pacman -U FILE.pkg.tar.zst`
after installing its dependencies. The old `build-artix-package.sh` helper was
removed.

### Temporary pipx fallback

If `python-camelot` cannot currently be built from the AUR, install the complete
application into one pipx environment. Installing Camelot alone with pipx is not
enough: pacman's Python cannot import packages from a different pipx environment.

Keep the working pacman packages visible and let pipx supply only missing Python
dependencies:

```sh
sudo pacman -S --needed python-pipx
pipx ensurepath
cd /path/to/summit_form_converter
pipx install --system-site-packages --force .
summit-form-converter
```

For development, use `--editable` so source changes apply immediately:

```sh
pipx install --system-site-packages --force --editable .
```

Confirm that Camelot was installed into the same environment:

```sh
pipx runpip summit-form-converter show camelot-py
pipx runpip summit-form-converter check
```

The pipx environment must **not** contain its own PyQt6. The pip wheel lacks
`QtPdf`, so Python would load that module from pacman's `python-pyqt6`, which
uses a different Qt build, and the PDF viewer segfaults. If
`pipx runpip summit-form-converter list | grep -i pyqt6` shows anything, remove it:

```sh
pipx runpip summit-form-converter uninstall -y PyQt6 PyQt6-Qt6 PyQt6-sip
```

If pipx is configured to use its optional `uv` backend, which does not support
`--system-site-packages`, use `pipx install --force .` instead. That is larger
because pipx will install private copies of all dependencies, but remains fully
isolated from pacman. Remove the temporary installation later with
`pipx uninstall summit-form-converter` before installing the AUR package.

This is the fallback path; once the AUR dependency builds again, prefer the
pacman/AUR installation above.

## First start

The first time a source or pip/pipx install starts, Summit asks where its Python
libraries should come from, with two large buttons:

- **Virtual environment (recommended):** all packages are installed
  automatically in a local virtual environment that only Summit uses (needs
  internet access and about 2 GB). Progress is shown, and Summit starts when the
  installation finishes. A failed install can be retried; nothing is saved until
  it succeeds.
- **System libraries:** use the libraries already installed on the computer. You
  must install the required libraries yourself; the button lists them.

If the Python that launched Summit has no PyQt6, the same question is asked in
the terminal. The choice is stored in `Summit/runtime.json` in your config
directory and can be changed later in **Preferences → Dependencies and Python
runtime…**. Windows installer and distro-package builds ship their own libraries
and never ask.

Launcher options (`run.sh`, `run.bat`, `summit-form-converter`, `python src/main.py`):

| Option | Effect |
|---|---|
| `--first-run` | Show the first-start choice again, as if Summit had never been started. |
| `--debug` | Print each startup and runtime decision to the terminal, plus Python crash traces. `run.bat` keeps its window open. |
| `--help` | List the options. |

Options combine: `./run.sh --first-run --debug` replays the first start with tracing.

## GUI dependency manager

Open **Preferences → Dependencies and Python runtime…** to inspect installed
versions, installer metadata, and package locations in the base/system Python
and Summit's managed venv. Installer metadata is informational: an unknown
installer does not establish package-manager ownership. Native tools show their
executable locations separately. Refresh reads package metadata without importing
heavy libraries, with a **10-second limit per interpreter** and live progress.
A failed interpreter is reported without preventing the other from being scanned.
Before switching runtime, imports and Qt PDF compatibility are checked separately
with a **15-second limit**. When an import, extraction,
OCR, export, or project operation fails because of a missing/unusable dependency,
Summit offers to open this downloader. Choose **Yes** to inspect/install it, then
retry the operation; installation and retry are never automatic. Unrelated errors
retain their normal error dialog.

**Install Python packages into managed venv** creates an isolated environment
under `%LOCALAPPDATA%/Summit/runtime` on Windows or
`${XDG_DATA_HOME:-~/.local/share}/Summit/runtime` on Linux, then installs the
application packages and optional OCRmyPDF using pip. Downloads require internet
access. Before installation, Summit checks free space in the environment and
temporary-download locations, warning below **2 GiB** and **1 GiB** respectively.
These are estimates; the warning defaults to **No**, with **Yes** to continue
anyway. Pip downloads are not cached, reducing peak disk usage.
System Python is never modified. Linux distributions may require their
`python-venv`/`python3-venv` package before environment creation works.

Select native-tool rows to install Tesseract/Ghostscript through Windows
**winget** (one tool at a time), or Linux **apt-get, dnf, pacman, or zypper**.
The exact command is shown for confirmation; Linux graphical elevation requires
**pkexec**, and Windows installers may request administrator approval. Other
package managers require manual native-tool installation. OCR also needs language
data appropriate for the documents. Refresh after installing tools externally.

Above the table's two runtime columns are **Use system libraries** and **Use
virtual environment**; the chosen one turns green. Then click **Apply … and
restart** to save the choice. The selected runtime is checked
before restart; save your work first. Fresh installations still need Python and
PyQt6 to open this GUI in the first place. Missing application imports open the
dependency dialog instead of the main window. Qt PDF must come from the same Qt
build as the rest of PyQt6; incompatible runtimes are rejected.

## Content packs

Document-specific rules live separately from the application in **sfp_content_packs**.
The app supplies a data-only rule engine, not embedded Goodfellow extraction rules.
A normal application installation includes `pdfplumber` and timeout-bounded `regex`;
existing environments should update dependencies from `requirements.txt`.

In Data Studio choose **Auto**, **Generic table**, or an exact installed pack version.
Auto uses a pack only when exactly one document family matches; ambiguity falls back
to generic extraction with an explanation in **Extraction details**. Select an
optional company profile to add a mapped output sheet without changing raw values.

### Summit Forest Products packing list from any source

The **Summit Forest Products Packing List** profile (1.4.0 or later) is offered with
Auto, Generic table and every pack that lists one bundle per row. It reads:

- **bundle packs** by field ID (Turman Mercer packing list; Goodfellow tallies, where
  Pack ID is the bundle and Net the board feet; Dimension bundle tallies, where Total
  BFT is the board feet). With Auto, when several packs match (Turman's invoice and
  packing list), the one with bundle rows is used and the warning says so;
- **generic tables** whose column headings name the fields exactly (`Bundle #`,
  `Species`, `Thick`, `Grade`, `BF`, …). Total/Subtotal, blank and repeated heading
  rows are left out; a warning lists every column used and every field left blank;
- **any table** with **Make Summit packing list…** (Export step, or the Content packs
  menu): pick the sheet and the column for each field. This works after a scan without
  the profile, after editing, and for imported CSVs, and can replace an earlier list.

Bundle ID, Thickness, Species and Board feet are required; Grade and Status stay blank
when the source has none; Length(s) appears only when the source has lengths. Nothing is
inferred, and checks you cleared on the source sheet stay cleared on the list.

When the source also reads bundle tallies, a second sheet, **Bundle Tallies**, prints
one block a bundle:
its number, Species/Thickness/Grade, then a row a length across the width columns with
that row's **Pcs**, **BFT** and **M3**, and the bundle's own `Total`; the sheet ends with
one grand `Total`. A count whose width the scan could not read is kept as printed rather
than placed by guesswork, and a bundle whose rows do not match its printed totals has
those cells marked ✓ for you to check. Both sheets come first in the Excel, PDF and CSV
exports, unless you move them under **Tables to export**. A list you make or remake is
ticked for export even if an earlier one was not.

Use **Content packs…** to install a `.summitpack` archive or source directory,
inspect it, enable/disable packs, or remove installed versions. Developer source
packs are read-only from this UI. No pack scripts, shell commands or network hooks
are executed. Installation validates all rules and archive paths; it does not
execute the pack's regression fixtures automatically.

For this two-repository development layout, packs under the sibling
`sfp_content_packs/packs` directory are discovered automatically. Other source
collections can be configured with `SUMMIT_PACK_PATH` (semicolon-separated on
Windows, colon-separated on Linux). Installed packs live under
`%LOCALAPPDATA%\\SummitFormConverter\\packs` on Windows and
`$XDG_DATA_HOME/summit-form-converter/packs` (default
`~/.local/share/summit-form-converter/packs`) on Linux. Conflicting content under
the same pack ID/version is an error, not a silent replacement.

From the checkout root, using its Python environment (the modules are in `src/`):

```sh
export PYTHONPATH=src    # Windows: set PYTHONPATH=src
python -m contentpacks list
python -m contentpacks inspect ../sfp_content_packs/packs/goodfellow-tallies
python -m packengine test ../sfp_content_packs/packs/goodfellow-tallies
python -m contentpacks build ../sfp_content_packs/packs/goodfellow-tallies goodfellow-1.1.0.summitpack
python -m contentpacks install goodfellow-1.1.0.summitpack
```

Installed distributions also expose `summit-packs` and `summit-pack-test`. See
[PACK_FORMAT.md](PACK_FORMAT.md) for the version-1 rule contract and limits.
Projects and JSON exports retain pack/profile IDs, versions, content hashes,
recognition evidence and value provenance. Updating/removing a pack never
re-extracts an existing project; extracted results remain usable without it.
Re-import explicitly when you want new extraction rules applied.

Pack licenses are independent of the loader's technical format. Summit's
official packs are proprietary (`LicenseRef-Summit-Commercial`): use and
redistribution are governed by each pack's `LICENSE.txt`. Anyone may write and
distribute their own packs under any licence. See `LICENSE_STATUS.md`.

## Structured tally extraction

With the **Goodfellow tallies** content pack enabled, supported Detailed Tally
forms are parsed as repeated blocks, including side-by-side blocks, before trying
generic table engines. On Artix/Arch prefer `python-pdfplumber` from the AUR when
its dependency chain builds; use the existing isolated fallback environment when
it is unavailable. The legacy `plumber` extra remains an installation alias.

After importing a supported PDF, use the Data Studio sheet selector:

- **Tallies**: one record per block, with text IDs (leading zeros preserved),
  shared document fields, material, grade, totals, and review reasons.
- **Tally detail**: linked raw grid tokens with geometric row/column positions.
  Axis labels are assigned only when the OCR header is unambiguous. The app does
  not guess width/length semantics or silently repair OCR digits.
- **Raw extraction**: original text and bounding boxes, including unparsed pages.
  It is always the last sheet, after every pack and profile sheet, in the selector
  and so in exports, unless you move or untick it under **Tables to export**. An
  independent original-raw snapshot is retained in the extraction bundle even if the
  working sheet is edited; a JSON export leaves it out with the Raw extraction table.

Yellow cells need double-checking. The scan ticks every cell it flags (the same
cells the Review panel lists: review notes and low OCR confidence) with the **✓**
box next to the Reference box, the same mark you can set yourself. Untick a cell
once it matches the PDF; editing a cell also clears its mark (Preferences). Marks
are saved with the project and shaded in Excel and PDF exports, unless you untick
**Highlight cells marked ✓ to double-check** on the Export step. On the Summit
packing list, a bundle value the scan flagged is ticked on the main table too.
Select a sourced cell to jump to its PDF page and see
its exact location outlined both in the document view and in a larger, scrollable
contextual source crop. The document highlight follows zoom and scrolling. Missing
fields, duplicate tally IDs, ambiguous OCR, and unreliable grid totals remain flagged. Count
reconciliation runs only when row totals can be aligned reliably.

Sheet edits survive switching and project save/load. Edits conservatively invalidate
source links for the changed sheet so moved values never point to the wrong PDF
location; untouched sheets and original raw evidence remain available. Undo history
is sheet-local and resets when switching sheets.

Exports contain the tables ticked under **Tables to export** (every sheet by default,
in the Edit order): Excel writes one sheet per table, CSV a ZIP with one CSV per table
plus a `summit-export.json` manifest, PDF one section per table, and JSON the
extraction bundle — document details plus those tables with their provenance.
The converter also writes `<output>.extraction.json`
next to its export. Keep this companion with the output to retain review metadata.
Existing projects need a fresh PDF import to generate the structured extraction.
Generic PDFs still compare Camelot, pdfplumber, and geometric-layout candidates,
retaining the candidates for review rather than stopping at the first result.

## Workflow

Use the arrow at the bottom of the left panel (or **Ctrl+Shift+B**) to smoothly
collapse navigation into a numbered rail. The arrow remains available to expand it,
step names are shown on hover, and Summit remembers the layout.

Click a value in the source PDF to select its linked table cell. Summit opens
Data Studio, switches extraction sheets when needed, and scrolls the selected
cell into view. Links use recorded page/region coordinates, so identical values
on different pages remain distinct. Blank areas or values without source
coordinates do not select a guessed cell. Drawing, dragging, and Shift/Ctrl-click
table guides keep their own gestures. Selecting a table cell still highlights
its source in the PDF.

In **Edit → Source checks**, follow the numbered guide: select
an issue and compare the source; make a targeted correction; inspect the proposal
before applying it, then mark verified issues OK. Tool and finding explanations
update as you work. Expand **How each fix works** for the full reference, including
text, table, header, totals, ignore regions, table separators, manual correction,
review decisions and undo. Ignore regions skip content on the next extraction;
they do not repair numbers. No fix changes the original PDF.

1. Import a CSV or PDF from the welcome screen (drag and drop is supported).
2. Review and edit extracted values in the Data Studio. The source PDF opens
   alongside the table; selecting a cell highlights matching text in the PDF.
   Use **Detach** to move the PDF into its own window.
3. Use **Auto clean** to tidy whitespace and headers, or select cells and click
   **Run Tesseract on Selected** to re-read them from the PDF.
4. Review the inferred field map.
5. Choose the tables to export and their order, then export CSV, JSON, Excel, or PDF,
   or save a `.summitfc` project.

## Command line (no window)

Summit can convert documents unattended, with the same extraction and the same
export files as the window. On Windows use `summit-cli.exe` from the install
folder (the window program cannot print to a console); elsewhere use
`summit-form-converter` (or `summit-cli` from a pip install):

```sh
summit-form-converter convert scan.pdf invoice.pdf --out converted \
    --export xlsx,pdf,packing-list-pdf --recognition table --resolution 300 --project
```

Each input gets its exports plus `<name>.report.json`: the pack that recognized
it and why, warnings, the cells marked ✓ to double-check and why, open source
checks and totals that do not reconcile. The exit status is 0 when nothing needs
review, 2 when a person should check the result, and 1 when something failed.
Options mirror Scan options (`--pack`, `--profile`, `--recognition`,
`--resolution`, `--reread`, `--tally-layout`); `--default-settings` ignores your
saved Summit settings for a reproducible run. Inputs are never written, and an
existing output is replaced only with `--overwrite`.

Scripts and agents can also call one tool at a time and get JSON back:

```sh
summit-form-converter tools                      # every tool and its JSON schema
summit-form-converter tool read_sheet --open saved.summitfc --args '{"range": "A1:F20"}'
summit-form-converter tool edit_cells --open saved.summitfc --save fixed.summitfc \
    --args '{"cells": [{"cell": "D7", "value": "16"}], "reason": "page 2 reads 16"}'
```

Tools read and write files only inside `--root` folders (default: the current
folder). Every cell a tool writes is marked ✓ for a person to double-check, with
the value it replaced; open the saved project in Summit to review them.
`view_pages` and `view_region` render page images; `--images DIR` saves them.

## The Assistant (a model inside Summit)

The **Assistant** button in the document header opens a pane where a language model
works on the open document through Summit itself: it looks at the pages, reads the
tables, checks the cells Summit marked ✓, zooms into the spot a doubtful value was
read from, corrects what OCR misread and exports.

The pane is a chat: your messages on the right, the model's on the left, Markdown
rendered as it is meant to be read, and **Copy** / **Copy as Markdown** under every
message (with **Copy chat** in the header for the whole conversation). Enter sends,
Shift+Enter makes a new line, and **New chat** starts over without changing the
document.

- **Ask before changes** (the default): every change arrives as a card showing what it
  would do, the reason and the evidence. **Apply** makes it one undo step; **Reject**
  drops it.
- **Autopilot**: it works on its own. Each cell it writes is marked ✓ with who wrote
  it, why and the value it replaced, and **Undo run** puts the whole run back.

It never clears a ✓ mark, never guesses a value it cannot read, and cannot run
programs or read files outside its output folder and the document's own.
**Preferences → Assistant after extraction** can run it as soon as a document is read.

**Guided conversion: make a PDF look like an example.** If you already have the result
you want (a PDF, an Excel workbook or a CSV made by hand or by another program), choose
**File → Guided conversion…**, **Convert like an example…** on the Import step, or
**Guided…** in the Assistant. Give it the PDF to convert and the example, and add a few
words if you like. The assistant then works through Summit's own steps in order:
Import, Organize PDF, Scan options, Edit and Export. The window moves to each step as
the assistant reaches it, so you see the pack it picks, the tables it extracts and the
changes it makes. A bar at the top of the Assistant shows the five steps and which one
it is on; click a step to look at it. With **Stop before each step** on (the default), it
waits before leaving each step until you press **Continue** (or **Don't stop again**).
The example only shows the layout: every value comes from your PDF, and the example
file is never changed. With a cloud model, the example's pages go to the provider too.

**Signing in is the normal way to set it up.** **Preferences → AI assistant…** opens
with a sign-in box: pick the provider from the drop-down (today **Claude Pro or Max**;
providers Summit cannot drive yet say so) and press **Sign in**. Your browser opens,
you approve it there, and Claude shows you a code: Summit's window gives you the link
in a box with **Copy link** beside it, and takes the code you paste. The box then says
in plain words whether you are signed in, as whom, where the sign-in is kept and how
long is left; **Sign out** forgets it.

**Stay signed in on this computer** (on by default) keeps the sign-in past closing
Summit: in the system keychain when this computer has one, otherwise in a file only
you can read in Summit's own folder. Turn it off and you sign in again each time you
start Summit. Either way the token never reaches the settings file, a project, a log or
a report, Summit never sees your password, and the sign-in refreshes itself. Check what
your plan allows before using it for work.

Everything else is under **Advanced** in that dialog, closed until you ask for it: API
keys, the address, the other providers and the run limits. Ollama, LM Studio,
llama.cpp, vLLM, LocalAI and Jan run on your computer and send nothing away; OpenAI,
Anthropic, OpenRouter, Gemini, Groq, Mistral, DeepSeek, xAI, Together and Azure are
cloud services and are used only after you agree to what each document would send.
Keys come from your environment or the system keychain, never from Summit's settings
file. (Claude Pro/Max and ChatGPT plans can also be signed into instead of using a
key; see `AUTOMATION.md`.)

The same model can work unattended from the command line:

```sh
summit-form-converter agent scan.pdf --out done --provider ollama --model qwen2.5vl:7b \
    --task "Check every cell marked to double-check against the page and fix what OCR misread."
```

## AI agents (MCP)

Agent apps such as Claude Code, Claude Desktop, Codex, Cursor, VS Code and LM
Studio can drive Summit through its MCP server, `summit-form-converter mcp`
(`summit-cli.exe mcp` on Windows): they look at the pages, extract, check flagged
cells against zoomed views of the PDF, correct them with evidence and export.
Every value an agent writes is marked ✓ for you to check. Summit itself makes no
network connection, but the agent app passes what it sees to its model. Setup for
each app is in [AUTOMATION.md](AUTOMATION.md).

## PDF support

Text PDFs are handled with Camelot (`python-camelot` in the AUR). Scanned PDFs
can be processed with the optional AUR `ocrmypdf` package; the app reports an
actionable Artix/Arch package name if either component is unavailable. PDF
export itself uses Qt and needs no LaTeX.

## Packaging

- **Windows:** run `packaging/windows/build-installer.ps1` on native Windows with
  Python 3.12 x64 and Inno Setup 6. It builds and smoke-tests a self-contained app,
  then produces `dist/SummitFormConverter-VERSION-setup.exe`. No Python is required
  on the user's PC. `.github/workflows/windows-installer.yml` additionally installs,
  validates and uninstalls the result on native Windows runners.
- **Arch/AUR:** `packaging/aur/PKGBUILD` builds the source tarball produced by
  `sh packaging/make-source-tarball.sh TAG`. Use `packaging/prepare_aur.py` to
  populate the public source URL, real checksum and `.SRCINFO` for publication.
- **Other Linux:** freeze using `packaging/windows/summit.spec` on the oldest
  supported Linux baseline, run `packaging/windows/frozen_smoke.py`, then wrap it
  with `sh packaging/linux/build-portable.sh DIST/SummitFormConverter`. The result
  includes `install.sh`/`uninstall.sh`, creates a per-user menu entry, and leaves
  settings, projects and content packs separate. Its filename records the glibc
  build baseline. Linux portable CI builds on Ubuntu 22.04 rather than a rolling
  development distro.

All application releases include the GPL licence and corresponding source.
Official content packs remain separate. The installers are unsigned until the
owner arranges code signing; no AUR or public-release upload is automatic.


## License

Summit Form Converter is free software under the **GNU General Public License
v3.0 or later** (`GPL-3.0-or-later`); see `LICENSE` and `NOTICE`. Copyright (C)
2026 Constantine Luke Matthew Bubar.

Content packs are separate works with their own licences. Summit's official
packs are proprietary; you are free to write and distribute your own. The
Summit name is covered by `TRADEMARKS.md`, not the GPL.
