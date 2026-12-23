"""Keep a sheet's per-cell data with its cells when rows or columns move (pure, no Qt).

An extraction sheet stores more than text for each cell: its PDF source, cell
references, the "needs checking" mark, formulas, and each row's type (data,
group, subtotal, total). An edit that deletes, inserts, moves, sorts or
duplicates rows or columns describes where every new row/column came from as an
``origin`` list (the old index, or None for one the edit added). ``remap_sheet``
moves all of that data the same way, and ``reference_shifter`` rewrites formula
references the way Excel does, so =SUM(G6:G15) becomes =SUM(G6:G14) when one of
its rows is deleted and a reference to a deleted cell becomes #REF!.
"""
from __future__ import annotations

import copy
import re
from collections import defaultdict

# Per-sheet bundle entries that follow the table's rows/columns ('sheets' is the text).
# ``sheet_provenance`` records, per cell, which automation wrote the value and why.
SHEET_KEYS = ('sources', 'sheet_references', 'sheet_rechecks', 'sheet_formulas',
              'sheet_auto_formulas', 'sheet_row_styles', 'schemas', 'sheet_subtotals',
              'sheet_provenance')

# A cell reference (G6, $G$6) or range (G6:G15); never part of a name like LOG10(.
REFERENCE = re.compile(r'(?<![A-Za-z_$])(\$?)([A-Za-z]{1,3})(\$?)(\d+)'
                       r'(?:\s*:\s*(\$?)([A-Za-z]{1,3})(\$?)(\d+))?(?![\w(])')


def column_letter(index):
    """0 → A, 25 → Z, 26 → AA."""
    result = ''
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def column_index(letters):
    index = 0
    for char in letters.upper():
        index = index * 26 + ord(char) - 64
    return index - 1


def infer_origin(old_rows, new_rows):
    """Origins for an edit that did not say how its rows moved.

    Nothing is guessed from cell contents: rows stay in place only when their
    number is unchanged (otherwise every row counts as new, so no PDF source can
    end up on the wrong record); columns are matched by their unique names.
    """
    old_body, new_body = max(0, len(old_rows) - 1), max(0, len(new_rows) - 1)
    rows = list(range(new_body)) if new_body == old_body else [None] * new_body
    old_head = list(old_rows[0]) if old_rows else []
    new_head = list(new_rows[0]) if new_rows else []
    if len(old_head) == len(new_head):
        columns = list(range(len(new_head)))
    elif len(set(old_head)) == len(old_head):
        position = {name: index for index, name in enumerate(old_head)}
        columns = [position.get(name) for name in new_head]
    else:
        columns = [None] * len(new_head)
    return rows, columns


def reference_shifter(row_origin, column_origin, header_row, old_body, old_width):
    """A function that rewrites a formula's references after the edit, like Excel.

    Excel row ``header_row + 1 + i`` is body row i. A single reference follows its
    cell, or becomes #REF! if the cell was deleted. A range keeps the cells it had
    and takes in rows inserted inside it (not at its edges), so deleting a row in
    G6:G15 gives G6:G14 and inserting one gives G6:G16. If moved or sorted rows
    break a range apart, it becomes a list of ranges covering the same cells.
    """
    new_body, new_width = len(row_origin), len(column_origin)
    if (list(row_origin) == list(range(old_body))
            and list(column_origin) == list(range(old_width))):
        return lambda formula: formula
    rows_of, columns_of = defaultdict(list), defaultdict(list)
    for new, old in enumerate(row_origin):
        if old is not None:
            rows_of[old].append(new)
    for new, old in enumerate(column_origin):
        if old is not None:
            columns_of[old].append(new)
    inserted_rows = [header_row + 1 + new for new, old in enumerate(row_origin) if old is None]
    inserted_columns = [new for new, old in enumerate(column_origin) if old is None]

    def excel_rows(number):
        body = number - header_row - 1
        if body < 0:  # title and header rows never move
            return [number]
        if body >= old_body:  # below the table: shifts with the table's length
            return [number + new_body - old_body]
        return [header_row + 1 + new for new in rows_of.get(body, ())]

    def columns(index):
        if index >= old_width:
            return [index + new_width - old_width]
        return columns_of.get(index, [])

    def runs(low, high, mapper, inserted):
        members = sorted({value for old in range(low, high + 1) for value in mapper(old)})
        if not members:
            return []
        first, last = members[0], members[-1]
        members = sorted(set(members).union(value for value in inserted if first < value < last))
        result, start = [], members[0]
        for current, following in zip(members, members[1:] + [None]):
            if following != current + 1:
                result.append((start, current))
                start = following
        return result

    def replace(match):
        column_dollar, letters, row_dollar, number, end_column_dollar, end_letters, end_row_dollar, \
            end_number = match.groups()
        if end_letters is None:
            new_rows, new_columns = excel_rows(int(number)), columns(column_index(letters))
            if not new_rows or not new_columns:
                return '#REF!'
            return f'{column_dollar}{column_letter(new_columns[0])}{row_dollar}{new_rows[0]}'
        low_row, high_row = sorted((int(number), int(end_number)))
        low_column, high_column = sorted((column_index(letters), column_index(end_letters)))
        row_runs = runs(low_row, high_row, excel_rows, inserted_rows)
        column_runs = runs(low_column, high_column, columns, inserted_columns)
        if not row_runs or not column_runs:
            return '#REF!'
        parts = []
        for first_column, last_column in column_runs:
            for first_row, last_row in row_runs:
                start = f'{column_dollar}{column_letter(first_column)}{row_dollar}{first_row}'
                if (first_column, first_row) == (last_column, last_row):
                    parts.append(start)
                else:
                    parts.append(f'{start}:{end_column_dollar}{column_letter(last_column)}'
                                 f'{end_row_dollar}{last_row}')
        return ','.join(parts)

    return lambda formula: REFERENCE.sub(replace, formula)


def shift_relative(formula, row_delta):
    """A formula pasted ``row_delta`` rows lower than where it was copied, as Excel
    pastes it: relative row numbers move with it, $-anchored ones stay, and one
    that would land above row 1 becomes #REF!."""
    if not row_delta:
        return formula

    def moved(dollar, number):
        value = int(number) if dollar else int(number) + row_delta
        return value if value >= 1 else None

    def replace(match):
        column_dollar, letters, row_dollar, number, end_column_dollar, end_letters, end_row_dollar, \
            end_number = match.groups()
        first = moved(row_dollar, number)
        if end_letters is None:
            return '#REF!' if first is None else f'{column_dollar}{letters}{row_dollar}{first}'
        last = moved(end_row_dollar, end_number)
        if first is None or last is None:
            return '#REF!'
        return (f'{column_dollar}{letters}{row_dollar}{first}:'
                f'{end_column_dollar}{end_letters}{end_row_dollar}{last}')

    return REFERENCE.sub(replace, formula)


def _sheet_entry(bundle, key, name):
    mapping = bundle.get(key) if isinstance(bundle, dict) else None
    return mapping.get(name) if isinstance(mapping, dict) else None


def rows_payload(bundle, name, rows, indexes, header_row, kinds=()):
    """Body rows ``indexes`` with their row type and everything kept per cell.

    This is what Copy/Cut rows remember so that pasting the rows brings their
    PDF sources, cell references, check marks and formulas along. ``bundle`` may
    be None (a plain table): then only the text and row types (``kinds``) count.
    """
    sources = _sheet_entry(bundle, 'sources', name)
    references = _sheet_entry(bundle, 'sheet_references', name)
    marks = _sheet_entry(bundle, 'sheet_rechecks', name)
    provenance = _sheet_entry(bundle, 'sheet_provenance', name)
    formulas = _sheet_entry(bundle, 'sheet_formulas', name)
    auto = _sheet_entry(bundle, 'sheet_auto_formulas', name)
    formulas = formulas if isinstance(formulas, dict) else {}
    auto = auto if isinstance(auto, dict) else {}
    if bundle is not None:
        kinds = _sheet_entry(bundle, 'sheet_row_styles', name) or []
    width = len(rows[0]) if rows else 0
    result = []
    for r in sorted(set(indexes)):
        if not 0 <= r < len(rows) - 1:
            continue
        cells = [{'source': copy.deepcopy(_cell(sources, r, c, lambda: None)),
                  'references': copy.deepcopy(_cell(references, r, c, list)),
                  'recheck': bool(_cell(marks, r, c, lambda: False)),
                  'provenance': copy.deepcopy(_cell(provenance, r, c, lambda: None)),
                  'formula': formulas.get(f'{r},{c}'), 'auto': auto.get(f'{r},{c}')}
                 for c in range(width)]
        result.append({'values': list(rows[r + 1]), 'kind': kinds[r] if r < len(kinds) else 'data',
                       'excel_row': header_row + 1 + r, 'cells': cells})
    return result


def install_rows(bundle, name, pasted, rows, header_row):
    """Give pasted body rows the row type and per-cell data they were copied with.

    ``pasted`` maps a body row of ``rows`` (the sheet after the paste) to its entry
    from ``rows_payload``. Formulas come along the way Excel pastes copied cells
    (see ``shift_relative``); a recorded subtotal formula stays recorded, so it is
    rebuilt for its new group.
    """
    body, width = max(0, len(rows) - 1), len(rows[0]) if rows else 0
    pasted = {j: row for j, row in pasted.items() if 0 <= j < body}
    if not pasted:
        return
    cells = {(j, k): (row.get('cells') or [])[k] if k < len(row.get('cells') or []) else {}
             for j, row in pasted.items() for k in range(width)}

    def regrid(key, field, default):
        current = _sheet_entry(bundle, key, name)
        if current is None and not any(cell.get(field) for cell in cells.values()):
            return  # the sheet does not track this and no pasted cell has it
        grid = [[_cell(current, r, c, default) for c in range(width)] for r in range(body)]
        for (j, k), cell in cells.items():
            value = cell.get(field)
            grid[j][k] = copy.deepcopy(value) if value is not None else default()
        bundle.setdefault(key, {})[name] = grid

    regrid('sources', 'source', lambda: None)
    regrid('sheet_references', 'references', list)
    regrid('sheet_rechecks', 'recheck', lambda: False)
    regrid('sheet_provenance', 'provenance', lambda: None)

    def shifted(formula, j):
        return shift_relative(formula, header_row + 1 + j - pasted[j].get('excel_row', header_row + 1 + j))

    for key, field in (('sheet_formulas', 'formula'), ('sheet_auto_formulas', 'auto')):
        store = _sheet_entry(bundle, key, name)
        wanted = {f'{j},{k}': shifted(cell[field], j) for (j, k), cell in cells.items() if cell.get(field)}
        if not isinstance(store, dict):
            if store is not None or not wanted:
                continue  # nothing to add, or an old file's marker that Summit rebuilds itself
            store = {}
        for j, k in cells:
            store.pop(f'{j},{k}', None)
        store.update(wanted)
        bundle.setdefault(key, {})[name] = store

    kinds = _sheet_entry(bundle, 'sheet_row_styles', name)
    if kinds is not None or any(row.get('kind', 'data') != 'data' for row in pasted.values()):
        kinds = (list(kinds or []) + ['data'] * body)[:body]
        for j, row in pasted.items():
            kinds[j] = row.get('kind') or 'data'
        bundle.setdefault('sheet_row_styles', {})[name] = kinds


def _cell(grid, row, column, default):
    if row is None or column is None or not isinstance(grid, list) or row >= len(grid):
        return default()
    line = grid[row]
    if not isinstance(line, list) or column >= len(line):
        return default()
    return line[column]


def remap_sheet(bundle, name, old_rows, new_rows, row_origin, column_origin, header_row,
                keep_source=None, clear_rechecks=True, edited=True):
    """Move sheet ``name``'s per-cell data to match an edit; return the edited cells.

    ``row_origin[j]`` / ``column_origin[k]`` is the old body row / column that new
    body row j / column k came from, or None if the edit added it. When ``edited``,
    a cell whose text differs from the cell it came from counts as typed over: it
    loses its formula (kept in the auto-formula record, so Summit remembers the
    override), its "needs checking" mark if ``clear_rechecks``, and its PDF source
    unless ``keep_source(source, column)`` returns one to keep.
    """
    old_body = max(0, len(old_rows) - 1)
    old_width = len(old_rows[0]) if old_rows else 0
    pairs = [(j, k, r, c) for j, r in enumerate(row_origin) for k, c in enumerate(column_origin)]
    changed = []
    if edited:
        for j, k, r, c in pairs:
            if r is None or c is None:
                continue
            old = old_rows[r + 1][c] if r + 1 < len(old_rows) and c < len(old_rows[r + 1]) else ''
            new = new_rows[j + 1][k] if j + 1 < len(new_rows) and k < len(new_rows[j + 1]) else ''
            if old != new:
                changed.append((j, k))

    def regrid(grid, default):
        seen, result = set(), []
        for r in row_origin:
            line = []
            for c in column_origin:
                value = _cell(grid, r, c, default)
                if r is not None and c is not None:
                    if (r, c) in seen:  # a duplicated row gets its own copy
                        value = copy.deepcopy(value)
                    seen.add((r, c))
                line.append(value)
            result.append(line)
        return result

    def entry(key):
        mapping = bundle.get(key)
        return mapping.get(name) if isinstance(mapping, dict) else None

    schema = entry('schemas')
    if schema:
        bundle['schemas'][name] = [
            schema[c] if c is not None and c < len(schema) else
            {'id': f'column_{k + 1}', 'label': new_rows[0][k] if new_rows else '', 'type': 'text'}
            for k, c in enumerate(column_origin)]
    kinds = entry('sheet_row_styles')
    if kinds is not None:
        from subtotals import promote_spacers
        kinds = [kinds[r] if r is not None and r < len(kinds) else 'data' for r in row_origin]
        bundle['sheet_row_styles'][name] = promote_spacers(kinds, new_rows, {j for j, _ in changed})
    if entry('sheet_references') is not None:
        bundle['sheet_references'][name] = regrid(entry('sheet_references'), list)
    if entry('sources') is not None:
        sources = regrid(entry('sources'), lambda: None)
        for j, k in changed:
            sources[j][k] = keep_source(sources[j][k], k) if keep_source else None
        bundle['sources'][name] = sources
    if entry('sheet_rechecks') is not None:
        marks = regrid(entry('sheet_rechecks'), lambda: False)
        if clear_rechecks:
            for j, k in changed:
                marks[j][k] = False
        bundle['sheet_rechecks'][name] = marks
    if entry('sheet_provenance') is not None:
        provenance = regrid(entry('sheet_provenance'), lambda: None)
        for j, k in changed:
            provenance[j][k] = None  # typed over: no longer the value automation wrote
        bundle['sheet_provenance'][name] = provenance

    shift = reference_shifter(row_origin, column_origin, header_row, old_body, old_width)
    rows_of, columns_of = defaultdict(list), defaultdict(list)
    for new, old in enumerate(row_origin):
        if old is not None:
            rows_of[old].append(new)
    for new, old in enumerate(column_origin):
        if old is not None:
            columns_of[old].append(new)

    def moved(formulas):
        result = {}
        for key, formula in formulas.items():
            r, c = (int(part) for part in key.split(','))
            for j in rows_of.get(r, ()):
                for k in columns_of.get(c, ()):
                    result[f'{j},{k}'] = shift(formula)
        return result

    formulas = entry('sheet_formulas')
    if formulas is not None:
        formulas = moved(formulas)
        for j, k in changed:
            formulas.pop(f'{j},{k}', None)
        bundle['sheet_formulas'][name] = formulas
    auto = entry('sheet_auto_formulas')
    if isinstance(auto, dict):
        bundle['sheet_auto_formulas'][name] = moved(auto)
    settings = entry('sheet_subtotals')
    if settings:
        def new_column(old):
            found = columns_of.get(old) if old is not None else None
            return found[0] if found else None
        settings = dict(settings)
        for key in ('group_column', 'label_column'):
            if settings.get(key) is not None:
                column = new_column(settings[key])
                if column is None:
                    settings.pop(key)
                else:
                    settings[key] = column
        if 'columns' in settings:
            settings['columns'] = sorted(column for column in map(new_column, settings['columns'])
                                         if column is not None)
        bundle['sheet_subtotals'][name] = settings
    return changed
