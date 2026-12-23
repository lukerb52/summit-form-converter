# Summit content pack format, version 1

A pack is a directory, or a ZIP archive with extension `.summitpack`, whose root
contains `manifest.json`. It contains data, not importable application code. The
reference validator is `contentpacks.load_pack`; the interpreter is `packengine`.
The separate `sfp_content_packs` repository contains complete examples.

## Manifest

Required keys: `format_version: 1`, `engine_api: 1`, `type` (`extraction` or
`profile`), `id`, `name`, `version`, `publisher`, and `license`. Optional keys are
`description` and `requires`. IDs are portable lowercase identifiers using
letters, digits, dots and hyphens. Releases use numeric `major.minor.patch` versions
without prerelease suffixes. Unsupported format/API versions and capabilities are
rejected. Supported capabilities are `pdf.words`, `repeating-blocks`, `numeric-grid`
and the opt-in `geometry-grid`, `geometry-grid-v2`, `detail-context`, `grid-subtotals`,
`grid-total-columns`, `summary-rows`, and `supplemental-tallies` extensions, plus the
profile-only `any-base-pack` (engine API remains 1).
The license string is metadata, not permission granted by the engine. Use an SPDX
identifier or a `LicenseRef-` name. The pack format and engine are GPL-3.0-or-later,
but packs are separate data works: third parties may license their packs however
they choose.

Files contribute to a deterministic SHA-256 digest: sorted relative paths, lengths
and exact bytes. An installed ID/version is immutable; changed content requires a
new version. A digest detects conflicting/corrupt copies, **not publisher identity**.
Version 1 has no signature verification, automatic updates or license-key service.

## Extraction pack files

### `recognition.json`

```json
{
  "all": ["(?i)Tally\\s*:", "(?i)Pack\\s*:"],
  "any": ["(?i)Example Supplier", "(?i)Detailed Tally"],
  "min_anchors": 1
}
```

Each page must match every `all` pattern, at least one `any` pattern (unless that
array is empty), and enough anchors from `extraction.layout.anchor_pattern`.
An anchor must match a **whole PDF word token**. At least one anchor is always
required. Recognition operates on line-ordered text with page boundaries retained.
Scores express rule coverage, not an accuracy probability. Auto considers the
newest enabled version per extraction ID, selects only one matching document
family, and otherwise uses generic extraction. Errors are reported in recognition
evidence. Explicit selection can pin an older installed version; it never bypasses
page recognition or safety bounds. Recognized and unrecognized pages can coexist;
unparsed pages remain in Raw extraction with warnings.

### `extraction.json`

- `layout`: `anchor_pattern`, `column_gap_ratio`, `padding`, `line_tolerance`.
  Coordinates and tolerances are PDF points from the top-left. Anchors cluster by
  x-coordinate; each column is split vertically at its successive anchors.
- `fields`: array of definitions with `id` (stable snake_case), `label`, `scope`
  (`document`, `block`, or `grid` with `grid-total-columns`), `pattern`, `required`
  (boolean), `type` (`text` or `integer`), and `inherit` (boolean).
- `grid`: `after_pattern`, `exclude_pattern`, `axis_marker`, `total_pattern`,
  `count_field`, and `id_field`. The last two reference field IDs.

Each field pattern must have a capture group 1. The interpreter returns its first
nonempty match within the appropriate line groups. Document fields are searched
above the first anchor; `inherit: true` carries their last observed value across
pages, retaining its **original page provenance**. Block fields are searched inside
their block. Generated `record_id`, `page` and `review` fields cannot be overridden.
IDs should use `text` even if they consist of digits. Integer fields preserve their
raw string, while exposing an integer parsed value only for unambiguous ASCII
digits. Use constrained boundaries in patterns to avoid extracting a numeric
prefix from malformed text such as `12O`, `1,218` or `12.5`.

The grid begins after the last matching `after_pattern` line in a block. Lines
matching `exclude_pattern` are excluded from grid interpretation, not from raw
preservation. Grid tokens are retained even when their meaning is unclear. A clean
grid header must have the configured axis marker and distinct numeric labels;
alignment and row totals are then checked geometrically. The engine does not guess
width/length semantics, repair OCR digits or invent missing cells.

This first rule API supports repeating anchored blocks and numeric grids, not
every possible PDF layout. New supplier rules that fit these primitives need no
Python changes. New kinds of operation require a reviewed engine API extension,
not executable code hidden in a pack.

### `schemas/records.json` and `schemas/details.json`

Each is `{ "name": "Sheet name", "columns": [...] }` with optional `role` set to
`main` or `extra`. If omitted, records default to main and details default to extra.
Each column has `id`, `label`, and `type` (`text` or `integer`). Names must be valid
Excel sheet names and distinct; `Raw extraction` is reserved and is always the last
sheet, after every pack and profile sheet. Labels and IDs are unique
within a schema. Record schemas must expose `record_id`, `page`, `review` and the grid's
ID/count fields; other field IDs can be omitted from the displayed projection.

The detail schema must expose these canonical IDs (labels/order are configurable):
`record_id`, `tally_id`, `page`, `grid_row`, `grid_column`, `row_label`,
`column_label`, `value`, `review`. `tally_id` is the version-1 compatibility name for
the parent identifier chosen by `grid.id_field`, not a hard-coded supplier rule.
Grid row/column numbers describe token positions; raw axis labels are assigned
only when geometry and the header are interpretable.

### Summary rows (capability `summary-rows`)

Use `summary_rows` **instead of** `grid` for a single aggregate table on each
recognized page. Provide `row_pattern` (matches an item line), `end_pattern`
(stops scanning at the footer), `row_radius` (up to 72 PDF points), and `columns`
(one non-overlapping `[left, right)` range per block field, relative to the
left edge of the first header anchor). Words are assigned to the nearest item
baseline within the radius, then to columns by horizontal center. A field
pattern runs against its cell only and may capture wrapped text. Document
fields still read from above the anchor; set `inherit` to false for page-local
metadata. There is no details schema or grid count reconciliation. Include all
configured fields plus `record_id`, `page`, and `review` in the records schema.
`record_id` is a generated row ordinal, not a printed source identifier.

The optional `validation.row_totals` object accepts `pattern` and `fields`.
The first matching line ends the table and supplies the printed totals in the
corresponding integer block columns. Each field is checked independently;
missing or unreadable numbers make its check unavailable. Mismatches and
unavailable checks are attached to the affected records. Totals remain in Raw
extraction and never become records.

#### Supplemental tally sheet

A summary pack can describe a secondary sheet of observed grid rows, grouped by
printed bundle ID. Declare `supplemental-tallies` alongside `summary-rows` in
manifest `requires` and add `tally_sheet` beside `summary_rows` in `extraction.json`:

```json
"tally_sheet": {
  "name": "Detailed Tallies",
  "bundle_pattern": "(?i)\\bBundle\\s+ID\\s*:?\\s*([0-9]+)\\b",
  "grid_pattern": "(?i)^Length\\b"
}
```

These three keys are required; no others are allowed. `bundle_pattern` captures
 the printed identifier in group 1; `grid_pattern` identifies the grid header.
For example, a *Multiple Bundle Tally* page repeats `Bundle ID: 2015315`-style
headings followed by a `Length` header and detail rows. Those rows describe
what was observed for that bundle; they are not additional summary records and
must not replace or be added to the summary totals. Both patterns follow the
usual bounded regex rules. `name` must be a valid Excel sheet name, distinct
(case-insensitively) from the records sheet, `Raw extraction`, and `History`.

### `validation.json`

- `unique_fields`: array of `{ "field": "field_id", "message": "..." }`.
- `ambiguous`: array of `{ "field": "field_id", "pattern": "...", "message": "..." }`.
- `reconcile_count`: boolean enabling reliable grid-total/count comparison.

Missing required fields, ambiguous values, duplicate identifiers, unreadable grids,
and unavailable reconciliation remain explicit review issues. Unavailable checks
are not represented as successful checks. Optional missing fields can be blank.
Rules do not silently correct OCR or delete records.

## Company profile pack

A profile has a manifest of type `profile`, plus `profile.json`:

```json
{
  "base_pack": "org.example.supplier",
  "name": "Receiving",
  "columns": [
    {"field": "bundle_id", "label": "Bundle"},
    {"field": "material", "label": "Material", "mapping": {"HARD MAPLE": "HM"}}
  ]
}
```

The base ID targets an extraction family; fields are resolved against the selected
version's record schema at runtime. Unknown fields and conflicting sheet names
are rejected. Mapping is exact, case-sensitive text lookup; an unmapped value is
unchanged. The profile adds a sheet and never overwrites raw or extracted values.
`sheet_role` can be `main` or `extra` (default `main`); main-data sheets are listed
and exported before extras. `style` is an optional safe palette object containing
only six-digit hex colors for `accent`, `header_fill`, `header_text`, `group_fill`,
`row_fill`, and `border`, plus optional plain-text `title` and `subtitle` (120
characters maximum). It affects the Edit table and styled exports; it cannot
contain scripts, formulas, HTML, CSS, arbitrary templates, or executable code.

`pdf_layout` may only be `summit_packing_list_v1`. It turns the profile sheet into
an editable packing-list report (bundle rows grouped by product, subtotal and total
rows that are live Excel formulas) and keeps the projected rows in a `Bundle Data`
extra sheet; its columns must project exactly the packing-list fields, without
mappings. With it, `group_heading` chooses how each product group starts: `title`
(default) adds a heading row naming the group, `blank` an empty spacer row (row type
`blank`). Neither is counted in subtotals; text typed into a spacer makes it a data row.
The report shows a Length(s) column only when its source has a `lengths` field.

`tally_sheet` (an object, optionally `{"name": "Bundle Tallies"}`) adds a second main
sheet whenever the extraction reads bundle tallies: one block a bundle — its ID, then
`Species`/`Thickness`/`Grade`, then a row a length across the width columns (3 to 17
as printed, plus any nominal width from 3 to 30 the source read) with that row's
**Pcs**, **BFT** and **M3**, a `Total` row from what the bundle prints, a spacer, and
one grand `Total`. It changes nothing on the packing-list sheet itself. Blocks follow
the packing list's bundle order. A count whose width the scan could not read is kept
in a `Counts as printed` column rather than placed by guesswork, and a block the tally
reader could not reconcile has its total ticked ✓. When the source reads no
length × width detail there is no tallies sheet at all. A base pack sheet that already
owns the name moves aside to `Tally Data` (role `extra`), as the projected rows move
to `Bundle Data`, and gets its name back if the profile is removed.

### Packing lists from any pack (capability `any-base-pack`)

A bundle packing-list profile (`pdf_layout` with the bundle fields `bundle_id`,
`thickness`, `material`, `grade`, `treatment`, `board_feet`) may set `"base_pack": "*"`
and must then declare `"requires": ["any-base-pack"]` (older engines reject it). No
other profile may use `*`: only these fields share a meaning across suppliers.
Such a profile reads:

- **any extraction pack whose record schema has `bundle_id`, `thickness`, `material`
  and `board_feet`**, by field ID. `grade`, `treatment`, `lengths` and `bundle_count`
  are read when present and otherwise left blank. To feed it, a pack gives these
  canonical IDs to its own fields (with any display label): one row per physical
  bundle/pack, `bundle_id` its printed bundle or pack number, `board_feet` its
  measured footage. Packs without them keep working; they just cannot feed it
  automatically.
- **a generic table** (Generic table mode, or Auto when no pack matched), by exact
  column headings: case, spaces and punctuation other than `#` are ignored, so
  `Bundle #`, `BUNDLE#` and `Bundle #:` agree; nothing matches by similarity, and a
  field named by two columns is left for the user. Blank rows, repeated heading
  rows, rows typed as headings/totals and printed Total/Subtotal rows (judged only
  on the mapped cells, and never when the row names a bundle ID) are left out, since
  the report sums its own. A warning names each column used and each field left blank.
- **any table the user chooses** with *Make Summit packing list…* (Export step or
  Content packs menu), column by column. This also works for imported CSVs and
  replaces an earlier packing list after confirmation, leaving every other sheet as is.

An any-pack profile never blocks extraction: with Auto, when several packs match and
exactly one of them has bundle rows, that one is used (the warning says so); a pack or
table it cannot read keeps its extraction and gets a warning instead of the sheet.
Profiles that name one base pack behave as before and still require that pack.

The ordinary Excel, PDF, CSV, and JSON exports use the current edited tables
verbatim, in the Edit order (main first, then extra, Raw extraction last). The Export
step's **Tables to export** list lets the user untick tables and reorder them; every
format follows it, and its default is every table in the Edit order. Excel writes one
sheet per exported table; PDF writes a section per table; CSV writes a ZIP containing
one CSV per table and a manifest preserving roles/styles; JSON retains the bundle's
metadata and every per-sheet entry for the exported tables (`original_raw` goes when
Raw extraction is left out). Packs cannot choose or hide exported tables; leaving a
table out never removes it from the document or the project.
Project saves likewise retain all sheets and profile metadata. Formatting is applied
where the target format supports it; CSV row data stays plain text, with style data
preserved in the bundle manifest.
## Provenance and projects

Bundles include the selected extraction/profile ID, version and digest, recognized
candidates and evidence, stable schema IDs, sheets and cell sources. Field sources
include page/bbox, rule ID, raw text, parsed value, normalized value and issues.
Profile sources preserve the original source and add their normalization rule.
`original_raw` is an independent snapshot, not the editable working raw sheet.
Multi-sheet CSV exports are ZIP bundles; project archives and JSON exports preserve
all role/style metadata of the tables they hold. Excel and PDF exports include every
editable sheet ticked for export (all by default). Previously saved results remain
usable without installed packs and are not silently re-extracted.

## Safety limits

Only `.json`, `.md`, `.txt`, and `.pdf` pack files are accepted. Directories/files
must not be symlinks. Archives reject traversal, absolute/drive/UNC paths,
backslashes, portable reserved names, links/special files, duplicate paths
(case-insensitive), and excessive member counts or expanded size. Limits: 100
files, 4 MiB per file, 16 MiB expanded content. JSON must be UTF-8 with unique keys
and no nonfinite numbers. Schema arrays have at most 256 entries.

Regex patterns are at most 512 characters and are evaluated with the `regex`
library's 25 ms per-operation timeout and a 65536-character input bound. Rule phases have a
30-second budget; PDFs have limits of 1000 pages, 30000 words/page, 500000 total
words, 2097152 text characters/page and 200000 detail tokens. Larger/unsupported documents can
use Generic table mode or be split. These controls constrain the rule interpreter;
they do not replace PDF-library security updates or OS process/resource isolation.
No filesystem/network operation or customer-code execution is exposed to rules.

## Geometry grid extension

`grid.geometry` requires manifest capability `geometry-grid`. Older engines reject
that capability; packs without this object retain the original API 1 behavior.
The object has exactly five required keys:

- `column_pattern`, `row_pattern`: full-token regexes with capture 1 giving the
  normalized axis label. Existing regex bounds/timeouts apply. No OCR repair.
- `total_row_pattern`: full-token regex identifying a leading total-row label.
- `alignment`: `left`, `center`, or `right` bounding-box position, applied to both
  header and quantity words.
- `tolerance`: finite positive point distance at most 30; booleans are invalid.

The first selected grid line contains only column labels, with no leading marker
or totals column. Later lines start with row labels. Column/row meanings are
pack-defined (e.g. lengths across columns, widths down rows). Each quantity must
match exactly one header position within tolerance. Duplicate cell positions or
header spacing at most twice tolerance are flagged. Missing cells stay absent,
never shift subsequent values and never become invented zeroes. A damaged axis
has an empty normalized label and review flag; independent readable axes survive.

Printed totals emit `grid_row: "total"`, `row_label: "TOTAL"`, never data cells.
When `reconcile_count` is enabled, every column needs a readable printed total;
column sums and their aggregate are checked against totals and parent count.
Unreadable row labels, non-ASCII/noninteger quantities, duplicate totals or
positional ambiguity block reconciliation instead of causing inferred repairs.
Unreadable total labels remain raw, flagged rows rather than guessed totals.
Raw values and bboxes survive. Detail provenance additionally has `raw_text`,
`parsed_value`, `normalized_value` (null if uncertain), and issues. Existing
confidence/review handling applies. Legacy `axis_marker` and `total_pattern` keys
remain required for schema compatibility but geometry mode uses its own patterns.

## Complete sparse grids and contextual details

Packs declaring both `geometry-grid` and `geometry-grid-v2` may add these optional
`grid.geometry` keys. Legacy packs retain their original behavior:

- `row_label_zone` (boolean): collect label fragments only in the separate band
  left of the quantity columns. Rows with missing labels retain **all** count
  tokens, including single-token rows, with review issues rather than guessed labels.
- `header_merge_gap` (positive number, at most 20 PDF points): merge adjacent
  fragments in the heading row before assigning axes. Only headings merge; split
  quantity tokens remain separate, flagged evidence.
- `header_alignment` (`left`, `center`, `right`): independently choose heading
  positions; `alignment` still controls quantity positions.
- `end_pattern` (bounded regex): stop the grid before the first matching line,
  before applying exclusion rules. Useful for preventing footer totals from
  becoming piece counts when OCR corrupts their labels.

Geometry rows retain `row_label_raw` and `column_label_raw` strings. For v2,
row and heading provenance have their own boxes instead of borrowing the
quantity box. Uncertain quote marks remain review issues; digits are never
replaced, combined, or invented.

With `detail-context`, the detail schema may additionally include declared
extraction field IDs (such as material, grade, and thickness), plus
`row_label_raw` and `column_label_raw`. The canonical nine detail IDs remain
required, but their display labels/order are configurable. Context values and
source boxes come from the parent record. Original words, quantities and Raw
extraction remain available. Older engines reject these capability requirements
rather than silently misreading the new schema.

## Named per-column subtotals

With `grid-subtotals`, a pack can add `grid.geometry.subtotal_rows`, a list of
one to eight rules. Each rule defines a detail schema field (`field`), a regex
that matches the whole printed row label (`pattern`), and the extraction field
holding its grand total (`total_field`). Use distinct fields and totals for each
rule. For example:

```json
{"field":"length_board_feet","pattern":"(?i)B\\s*/\\s*FT","total_field":"board_feet"}
```

Subtotal values align to the printed column headings, keep their own source
boxes, and appear in the named detail column rather than in `value` or
`row_label`. After the first recognized subtotal, unrecognized rows are kept
in Raw extraction and flagged instead of treated as grid data. The rule tied
to `grid.count_field` supplies the printed column counts for count reconciliation.
Other complete subtotal rows are checked against their configured grand totals.
Packs without the capability keep their existing behavior.

## Per-row total columns (capability `grid-total-columns`)

Many tallies print each row's totals at its right end (e.g. `Pieces` and `Footage`
per length) and the block's totals on an unlabeled row beneath. Declare
`grid-total-columns` (with `geometry-grid`) and add `grid.geometry.total_columns`,
one to eight rules, each with `field` (a new detail field holding that column's
values), `pattern` (a full-token regex for its heading) and `total_field` (the
extraction field for the block's printed total), plus an optional `rounded`
boolean:

```json
"total_columns": [
  {"field": "length_piece_count", "pattern": "(?i)Pieces", "total_field": "piece_count"},
  {"field": "length_board_feet", "pattern": "(?i)Footage", "total_field": "board_feet", "rounded": true}
]
```

The grid then reads as follows (it cannot be combined with `subtotal_rows`):

- The heading is the **first grid line that starts with `grid.axis_marker`** (the
  title over the row labels, e.g. `Length`; leading marks without a letter or digit
  are ignored); lines above it are not grid rows. Its
  remaining words are quantity column labels (`column_pattern`), except those matching
  a total-column rule, which must lie right of every quantity column.
- Row labels are the words left of the first quantity column. Tokens are placed by
  `alignment` within `tolerance`; anything right of the last quantity column falls to
  the nearest total column, and ink beyond the last heading (scanner edges, margin
  marks) is outside the table: it stays in Raw extraction only. Rows without any digit
  (printed rules) are skipped.
- The **last** row is the printed totals row when it has no row label and a token in a
  total column, or a label matching `total_row_pattern`. Its quantity-column tokens, if
  any, are printed column totals. An earlier row without a label is flagged, never
  merged into a neighbour.
- Each row total becomes its own detail row (value in its `field`, `value` blank), as
  do the printed totals (`grid_row: "total"`, `row_label: "TOTAL"`). Totals accept
  strict thousands groups (`1,055`); counts must be plain digits.

With `reconcile_count`, the rule whose `total_field` is `grid.count_field` is the
count column: each row's counts must equal its printed count, and all counts the
printed total (a row's unreadable count does not then block the check). Every other
column must sum to its printed total; `rounded` columns (rounded per row and in
total, like board feet) may differ by up to half a unit per row plus a half, and the
count column cannot be rounded. Printed column totals are compared with their
columns. A missing or ambiguous totals row, a mismatch, an unreadable heading or an
unavailable check is a review issue; nothing is repaired or moved between cells.

A field with `"scope": "grid"` is read from the printed totals row: its `pattern`
runs on the token under its column (capture group 1, as usual), and an integer field
there accepts strict thousands groups too. Each grid field must be some rule's
`total_field`; it cannot inherit and cannot be `grid.id_field`. A `total_field` read by
a block or document rule instead is compared with the printed total. The detail
schema must include each rule's `field`.

## Synthetic regression fixtures

`python -m packengine test PATH` loads `tests/*pages.json` as lists of
`{width,height,words}` pages. Words have `text,x0,x1,top,bottom`. Pair
`synthetic-pages.json` with `expected.json`; pair `unsupported-pages.json` with
`expected-unsupported.json` (other prefixes follow `expected-PREFIX.json`).
Expectations have `record_count` and optional `records`, `warning_contains`,
`review_contains`. Record comparisons use canonical field IDs and exact string
values, unordered by the configured parent identifier. A `record_count` of zero
requires rejection of that fixture. Customer documents should not be included
without explicit permission. Installation validates pack data but never runs
fixtures automatically.
