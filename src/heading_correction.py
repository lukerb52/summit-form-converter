"""Explicit, provenance-scoped heading corrections; no Qt or OCR inference.

Rows use bundle coordinates (header is row 0); source rows exclude the header.
A bundle belongs to one PDF. If a source also names a PDF, that identity is
included in the match, as well as its exact page, bbox and semantic axis.
"""
from copy import deepcopy
import re

AXES = {'row_label', 'column_label'}


def _field(bundle, sheet, column):
    schema = bundle.get('schemas', {}).get(sheet, [])
    if not isinstance(column, int) or not 0 <= column < len(schema):
        raise ValueError('Select a Length or Width label cell in the detail table first.')
    field = schema[column].get('id')
    if field not in AXES:
        raise ValueError('Select a Length or Width label cell, not an ID, raw OCR or quantity cell; then choose Correct shared heading.')
    return field


def _key(source, field):
    if not isinstance(source, dict) or source.get('rule_id') != 'grid.geometry.' + field:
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
    return (field, page, tuple(bbox), *(source.get(k) for k in ('pdf', 'pdf_path', 'source_pdf', 'source_path')))


def heading_value_for_fill(value, field):
    """Accept the printed unit mark for the selected axis, not OCR guesses."""
    suffix = "['′’]?" if field == 'column_label' else '["″”]?'
    match = re.fullmatch(r'([0-9]+)\s*' + suffix, str(value).strip())
    if not match or int(match[1]) <= 0:
        raise ValueError('Enter a positive whole number in the selected heading cell first.')
    return str(int(match[1]))


def plan_heading_correction(bundle, sheet, row, column, value=None, *, fill_unreadable=False):
    """Return an immutable-by-convention preview plan, without changing bundle.

    ``value`` must be an explicit positive ASCII integer, never inferred from
    raw OCR. ``cells`` contains (sheet, header-inclusive row, schema column).
    """
    field = _field(bundle, sheet, column)
    if fill_unreadable:
        rows = bundle.get('sheets', {}).get(sheet, [])
        if not isinstance(row, int) or not 0 < row < len(rows) or column >= len(rows[row]):
            raise ValueError('Select a filled Length or Width heading cell first.')
        value = heading_value_for_fill(rows[row][column], field)
    value = str(value)
    if not re.fullmatch(r'[0-9]+', value) or int(value) <= 0:
        raise ValueError('Enter a positive whole number using digits only (for example 15).')
    value = str(int(value))
    field = _field(bundle, sheet, column)
    rows = bundle.get('sheets', {}).get(sheet, [])
    sources = bundle.get('sources', {}).get(sheet, [])
    if not isinstance(row, int) or not 0 < row < len(rows) or row > len(sources) or column >= len(sources[row - 1]):
        raise ValueError('Select a sourced Length or Width data cell first.')
    key = _key(sources[row - 1][column], field)
    if key is None:
        raise ValueError('This label has no exact geometry heading source. Select a Length or Width cell with a highlighted PDF heading; re-read the table if no such cell is available.')
    cells = []
    for name, table in bundle.get('sheets', {}).items():
        schema = bundle.get('schemas', {}).get(name, [])
        for c, definition in enumerate(schema):
            if definition.get('id') != field:
                continue
            for r, origins in enumerate(bundle.get('sources', {}).get(name, []), 1):
                if r < len(table) and c < len(table[r]) and c < len(origins) and _key(origins[c], field) == key:
                    cell = (name, r, c)
                    if not fill_unreadable or cell == (sheet, row, column) or not str(table[r][c]).strip():
                        cells.append(cell)
    return dict(field=field, value=value, page=key[1], bbox=list(key[2]), cells=cells,
                anchor=(sheet, row, column), fill_unreadable=fill_unreadable,
                count=len(cells), before_bundle=deepcopy(bundle))


def apply_heading_correction(bundle, plan):
    """Return {bundle, before_bundle, changed_count}; never mutate the input.

    Refuse stale previews so intervening manual corrections cannot be lost.
    Raw label columns and original OCR source text are deliberately untouched.
    """
    if bundle != plan['before_bundle']:
        raise ValueError('The extraction changed after preview. Preview the heading correction again.')
    # Re-plan to validate externally supplied or altered plans.
    sheet, row, column = plan['anchor']
    checked = plan_heading_correction(bundle, sheet, row, column, plan['value'],
                                      fill_unreadable=plan['fill_unreadable'])
    if checked['cells'] != plan['cells'] or checked['field'] != plan['field']:
        raise ValueError('Heading correction preview no longer matches its sources.')
    result = deepcopy(bundle)
    changed = 0
    for name, r, c in checked['cells']:
        if result['sheets'][name][r][c] != checked['value']:
            changed += 1
        result['sheets'][name][r][c] = checked['value']
        source = deepcopy(result['sources'][name][r - 1][c])
        source.update(normalized_value=checked['value'], corrected_by_user=True,
                      annotation='User corrected shared heading after PDF comparison')
        source.setdefault('manual_normalizations', []).append(dict(
            normalized_value=checked['value'], corrected_by_user=True,
            annotation='Explicit shared heading correction', field=checked['field']))
        result['sources'][name][r - 1][c] = source
    return dict(bundle=result, before_bundle=deepcopy(bundle), changed_count=changed)
