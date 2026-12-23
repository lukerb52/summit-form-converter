"""Cells that show the same printed value on the PDF; no Qt.

Two cells are linked when both hold the same kind of field (the same column id
in the extraction pack's schema) and both were read from the same spot on the
same PDF page. That covers a heading printed once above many grid cells, and a
supplier, date or tally ID printed once in a header but repeated on every row
and on other sheets.

Location alone is not enough: one printed grid cell can feed the record ID, the
value and the review notes of the same row. Matching the field id as well keeps
an edit to the value from overwriting the ID or the notes.
"""
from __future__ import annotations

from copy import deepcopy
import re

# Bookkeeping columns that are never copied between cells.
NEVER_LINKED = {'record_id', 'review', 'page', 'grid_row', 'grid_column'}
_PDF_IDENTITY = ('pdf', 'pdf_path', 'source_pdf', 'source_path')
# Row types (``sheet_row_styles``) that head or sum up several records. Their cells
# carry the first covered record's PDF spot for reference only, so they never link:
# otherwise editing that record would offer to fill the heading's empty cells.
SUMMARY_ROWS = {'group', 'subtotal', 'total', 'grandtotal'}


def _summary_row(bundle, sheet, row):
    """True if header-inclusive ``row`` of ``sheet`` is a heading, subtotal or total."""
    kinds = (bundle.get('sheet_row_styles') or {}).get(sheet) or []
    return 0 < row <= len(kinds) and kinds[row - 1] in SUMMARY_ROWS


def linkable(definition) -> bool:
    """True for schema columns whose cells may be linked to each other."""
    if not isinstance(definition, dict):
        return False
    field = definition.get('id')
    if not isinstance(field, str) or not field or field in NEVER_LINKED:
        return False
    # Raw OCR columns are evidence of what was read; they are never rewritten.
    return not field.endswith(('_raw', '_ocr'))


def link_key(source, definition):
    """The (field, page, box, PDF identity) a cell was read from, or None."""
    if not linkable(definition) or not isinstance(source, dict):
        return None
    page, bbox = source.get('page'), source.get('bbox')
    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        return None
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    if any(not isinstance(x, (int, float)) or isinstance(x, bool) for x in bbox):
        return None
    if not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        return None
    return (definition['id'], page, tuple(bbox), *(source.get(k) for k in _PDF_IDENTITY))


def normalize(value, definition) -> str:
    """The value to write into every linked cell; ValueError if it doesn't fit the field."""
    text = str(value).strip()
    if not text:
        raise ValueError('An empty cell is not copied to linked cells.')
    field = definition.get('id')
    if field in ('row_label', 'column_label'):
        # Grid headings may be typed with their printed unit mark (15' or 8").
        from heading_correction import heading_value_for_fill
        return heading_value_for_fill(text, field)
    if definition.get('type') == 'integer':
        if not re.fullmatch(r'[0-9]+', text):
            raise ValueError(f"{definition.get('label') or field} must be a whole number.")
        return str(int(text))
    return text


def find_linked(bundle, sheet, row, column):
    """Every other (sheet, header-inclusive row, column) linked to the given cell."""
    schemas, sources = bundle.get('schemas', {}), bundle.get('sources', {})
    schema = schemas.get(sheet, [])
    origins = sources.get(sheet, [])
    if not 0 <= column < len(schema) or not 0 < row <= len(origins) or column >= len(origins[row - 1]):
        return []
    key = link_key(origins[row - 1][column], schema[column])
    if key is None or _summary_row(bundle, sheet, row):
        return []
    cells = []
    for name, table in bundle.get('sheets', {}).items():
        for c, definition in enumerate(schemas.get(name, [])):
            if not linkable(definition) or definition.get('id') != key[0]:
                continue
            for r, row_sources in enumerate(sources.get(name, []), 1):
                if (name, r, c) == (sheet, row, column) or r >= len(table) or c >= len(table[r]):
                    continue
                if _summary_row(bundle, name, r):
                    continue
                if c < len(row_sources) and link_key(row_sources[c], definition) == key:
                    cells.append((name, r, c))
    return cells


def mirrors(bundle, sheet, row, column, cells):
    """The subset of linked `cells` that are the edited cell itself on another sheet.

    A company profile builds its sheet row by row from the extraction's primary
    sheet and copies each cell's source (marking it with `profile_rule`). That
    copy is the same record's value, not another place the printed value
    appears, so it follows the edit instead of being offered as an "other cell".
    """
    sources = bundle.get('sources', {})

    def profiled(name, r, c):
        origins = sources.get(name, [])
        source = origins[r - 1][c] if 0 < r <= len(origins) and c < len(origins[r - 1]) else None
        return isinstance(source, dict) and 'profile_rule' in source

    edited_is_copy = profiled(sheet, row, column)
    return [(name, r, c) for name, r, c in cells
            if name != sheet and r == row and (edited_is_copy or profiled(name, r, c))]


def annotate(source, value, anchor):
    """A copy of a cell's source recording the linked edit; raw OCR text is kept."""
    result = deepcopy(source)
    sheet, row, _ = anchor
    note = f'Linked edit from {sheet} row {row}: same spot on the PDF'
    result.update(normalized_value=value, corrected_by_user=True, annotation=note)
    result.setdefault('manual_normalizations', []).append(
        dict(normalized_value=value, corrected_by_user=True, annotation=note))
    return result
