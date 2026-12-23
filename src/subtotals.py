"""Excel-style subtotal tools for Summit sheets (pure functions, no Qt).

TODO: replace the labelled "subtotal tabs" (rows labelled e.g. "KD — Subtotal" /
"Ash Total") with a better outline/grouping design in the future. Until then,
every exported summary cell must be Excel arithmetic (=SUM(...)), never a typed number.

A sheet is ``rows`` (header first) plus ``styles``: one row kind per body row
('data', 'group', 'subtotal', 'total', 'grandtotal', or 'blank' — an empty spacer
that starts a group like a heading does). Every function returns new
lists plus ``origin``: for each new body row, the old body index it came from, or
None for a row that was created. Callers use ``origin`` to carry cell sources,
references, recheck marks and formulas along with their rows.
"""
from __future__ import annotations

import math
import statistics

# Excel's Data → Subtotal "Use function" list, with the worksheet function each exports as.
FUNCTIONS = {
    'Sum': 'SUM', 'Count': 'COUNTA', 'Average': 'AVERAGE', 'Max': 'MAX', 'Min': 'MIN',
    'Product': 'PRODUCT', 'Count Numbers': 'COUNT', 'StdDev': 'STDEV', 'StdDevp': 'STDEVP',
    'Var': 'VAR', 'Varp': 'VARP',
}
SUMMARY_KINDS = ('subtotal', 'grandtotal')
DEFAULT_NUMERIC_HEADINGS = ('count', 'pieces', 'bf', 'm³', 'm3')
# Columns that describe a group (carried onto its subtotal row) rather than add up.
DESCRIPTIVE_HEADINGS = ('thickness', 'bundle #', 'length(s)', 'status', 'description')


def parse_number(text):
    cleaned = str(text if text is not None else '').replace(',', '').replace('$', '').strip()
    if not cleaned:
        return None
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def format_number(value):
    if value is None:
        return ''
    if float(value).is_integer() and abs(value) < 1e15:
        return f'{int(value):,}' if abs(value) >= 10000 else str(int(value))
    return f'{value:.3f}'.rstrip('0').rstrip('.')


def aggregate(function, texts):
    """Apply an Excel subtotal function to cell texts; None if there is nothing to show."""
    if function == 'Count':
        return float(sum(1 for text in texts if str(text).strip()))
    numbers = [n for n in (parse_number(text) for text in texts) if n is not None]
    if function == 'Count Numbers':
        return float(len(numbers))
    if not numbers:
        return None
    if function == 'Sum':
        return math.fsum(numbers)
    if function == 'Average':
        return math.fsum(numbers) / len(numbers)
    if function == 'Max':
        return max(numbers)
    if function == 'Min':
        return min(numbers)
    if function == 'Product':
        return math.prod(numbers)
    if len(numbers) < 2 and function in ('StdDev', 'Var'):
        return None
    return {'StdDev': statistics.stdev, 'StdDevp': statistics.pstdev,
            'Var': statistics.variance, 'Varp': statistics.pvariance}[function](numbers)


def numeric_columns(rows):
    """Columns Summit totals by default (Count, Pieces, BF, M³)."""
    return [index for index, label in enumerate(rows[0] if rows else [])
            if str(label).strip().casefold() in DEFAULT_NUMERIC_HEADINGS]


def summary_columns(rows, styles, extra=()):
    """Every column a summary row totals, for any pack: the default headings, any
    chosen columns, and any column where summary rows hold numbers. Those cells
    must be exported as spreadsheet formulas, never typed-in numbers."""
    styles = _styles(rows, styles)
    found = set(numeric_columns(rows)) | set(extra)
    for index, kind in enumerate(styles):
        if kind not in ('subtotal', 'total', 'grandtotal'):
            continue
        for column, text in enumerate(rows[index + 1]):
            heading = str(rows[0][column]).strip().casefold() if column < len(rows[0]) else ''
            if heading in DESCRIPTIVE_HEADINGS or any(word in heading for word in (
                    'thick', 'length', 'width', 'grade', 'species', 'id', '#', 'date', 'load')):
                continue
            if parse_number(text) is not None:
                found.add(column)
    return sorted(column for column in found if rows and column < len(rows[0]))


def _styles(rows, styles):
    body = max(0, len(rows) - 1)
    return list(styles[:body]) + ['data'] * max(0, body - len(styles))


def remove_subtotals(rows, styles):
    """Excel's "Remove All": drop subtotal and grand-total rows, keep everything else."""
    styles = _styles(rows, styles)
    keep = [index for index, kind in enumerate(styles) if kind not in SUMMARY_KINDS]
    return [rows[0][:]] + [rows[index + 1][:] for index in keep], [styles[i] for i in keep], keep


def apply_subtotals(rows, styles, group_column, columns, function='Sum', replace=True,
                    grand_total=True, label_column=None):
    """Excel's Data → Subtotal: a summary row after each change in ``group_column``.

    Only 'data' rows are grouped; group headers, blank spacers and totals end the
    current group and stay where they are. The label ("<value> Total") goes in ``label_column``
    (default: the group column). The grand total summarises detail rows only.
    """
    if function not in FUNCTIONS:
        raise ValueError(f'unknown subtotal function: {function}')
    if not rows or not 0 <= group_column < len(rows[0]):
        raise ValueError('choose a column to group by')
    columns = sorted({column for column in columns if 0 <= column < len(rows[0])})
    if not columns:
        raise ValueError('choose at least one column to subtotal')
    label_column = group_column if label_column is None else label_column
    if replace:
        rows, styles, origin = remove_subtotals(rows, styles)
    else:
        styles, origin = _styles(rows, styles), list(range(len(rows) - 1))
    width = len(rows[0])
    out_rows, out_styles, out_origin = [rows[0][:]], [], []
    group, key, everything = [], None, []

    def summary(kind, members, label):
        row = [''] * width
        for column in columns:
            row[column] = format_number(aggregate(function, [m[column] if column < len(m) else ''
                                                             for m in members]))
        if label_column not in columns or not row[label_column]:
            row[label_column] = label
        out_rows.append(row)
        out_styles.append(kind)
        out_origin.append(None)

    def close():
        nonlocal group, key
        if group:
            summary('subtotal', group, f'{key} Total'.strip())
            everything.extend(group)
        group, key = [], None

    for index, (row, kind) in enumerate(zip(rows[1:], styles)):
        if kind == 'data':
            value = str(row[group_column]).strip() if group_column < len(row) else ''
            if group and value != key:
                close()
            key = value
            group.append(row)
        else:
            close()
        out_rows.append(row[:])
        out_styles.append(kind)
        out_origin.append(origin[index])
    close()
    if grand_total and everything:
        summary('grandtotal', everything, 'Grand Total')
    return out_rows, out_styles, out_origin


def summary_sources(styles):
    """For each summary row, the body indexes it summarises (Excel's formula ranges).

    subtotal  → data rows since the previous subtotal/group/blank spacer/total;
    total     → subtotal rows since the previous total (a load total);
                a total labelled "grand total" sums the previous totals instead;
    grandtotal→ every data row since the previous grand total.
    """
    sources, detail, subtotals, totals, since_grand = {}, [], [], [], []
    for index, kind in enumerate(styles):
        if kind == 'data':
            detail.append(index)
            since_grand.append(index)
        elif kind == 'subtotal':
            sources[index] = ('data', detail)
            subtotals.append(index)
            detail = []
        elif kind == 'total':
            sources[index] = ('subtotal', subtotals or detail)
            totals.append(index)
            subtotals, detail = [], []
        elif kind == 'grandtotal':
            sources[index] = ('data', since_grand)
            since_grand, detail, subtotals = [], [], []
        else:  # group heading or blank spacer
            detail = []
    return sources, totals


def recalculate(rows, styles, columns=None, function='Sum'):
    """Recompute every subtotal/total/grand-total row from the cells above it."""
    styles = _styles(rows, styles)
    columns = numeric_columns(rows) if columns is None else columns
    out = [row[:] for row in rows]
    sources, totals = summary_sources(styles)
    for index, (_, members) in sorted(sources.items()):
        kind = styles[index]
        label = ' '.join(str(value) for value in out[index + 1]).casefold()
        if kind == 'total' and 'grand total' in label:
            members = [t for t in totals if t < index]
        use = function if kind != 'total' else 'Sum'
        for column in columns:
            if column >= len(out[index + 1]):
                continue
            texts = [out[m + 1][column] if column < len(out[m + 1]) else '' for m in members]
            value = aggregate(use, texts)
            out[index + 1][column] = format_number(value)
    return out


def _column_letter(index):
    result = ''
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _refs(letter, excel_rows):
    """G5,G6,G7,G9 → 'G5:G7,G9' (Excel ranges for contiguous rows)."""
    parts, start = [], None
    excel_rows = sorted(excel_rows)
    for position, row in enumerate(excel_rows):
        if start is None:
            start = row
        if position + 1 == len(excel_rows) or excel_rows[position + 1] != row + 1:
            parts.append(f'{letter}{start}' if start == row else f'{letter}{start}:{letter}{row}')
            start = None
    return ','.join(parts)


def summary_formulas(rows, styles, header_row=1, columns=None, function='Sum'):
    """Excel formulas for every summary cell: {'body_row,column': '=SUM(G5:G15)'}.

    ``header_row`` is the Excel row of the header, so body row i is Excel row
    header_row + i + 1 (matching the export and the formula bar).
    """
    styles = _styles(rows, styles)
    columns = summary_columns(rows, styles, columns or ())
    sources, totals = summary_sources(styles)
    excel_name = FUNCTIONS.get(function, 'SUM')
    formulas = {}
    for index, (_, members) in sorted(sources.items()):
        kind = styles[index]
        label = ' '.join(str(value) for value in rows[index + 1]).casefold()
        name = excel_name
        if kind == 'total':
            name = 'SUM'
            if 'grand total' in label:
                members = [t for t in totals if t < index]
        if not members:
            continue
        excel_rows = [header_row + member + 1 for member in members]
        for column in columns:
            formulas[f'{index},{column}'] = f'={name}({_refs(_column_letter(column), excel_rows)})'
    return formulas


ROW_KINDS = ('data', 'group', 'blank', 'subtotal', 'total', 'grandtotal')


def set_kind(styles, row_count, indexes, kind):
    if kind not in ROW_KINDS:
        raise ValueError(f'unknown row type: {kind}')
    styles = list(styles[:row_count]) + ['data'] * max(0, row_count - len(styles))
    for index in indexes:
        if 0 <= index < row_count:
            styles[index] = kind
    return styles


def promote_spacers(styles, rows, indexes):
    """Row kinds after typing into body rows ``indexes``: a 'blank' spacer that
    now holds text is an ordinary 'data' row, so what was typed counts."""
    styles = list(styles)
    for index in indexes:
        if (0 <= index < len(styles) and styles[index] == 'blank' and index + 1 < len(rows)
                and any(str(value).strip() for value in rows[index + 1] if value is not None)):
            styles[index] = 'data'
    return styles


def insert_subtotal_below(rows, styles, row_index, columns=None, function='Sum', label_column=None):
    """Add one subtotal row after ``row_index`` summarising the data block it ends."""
    styles = _styles(rows, styles)
    columns = numeric_columns(rows) if columns is None else columns
    at = row_index + 1
    out_rows = [r[:] for r in rows[:at + 1]] + [[''] * len(rows[0])] + [r[:] for r in rows[at + 1:]]
    out_styles = styles[:at] + ['subtotal'] + styles[at:]
    origin = list(range(at)) + [None] + list(range(at, len(styles)))
    if label_column is not None and 0 <= label_column < len(rows[0]):
        out_rows[at + 1][label_column] = 'Subtotal'
    out_rows = recalculate(out_rows, out_styles, columns, function)
    return out_rows, out_styles, origin
