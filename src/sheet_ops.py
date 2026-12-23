"""Pure spreadsheet operations for the Data Studio.

Every function takes ``rows`` -- a rectangular ``list[list[str]]`` whose first
row is the header -- and returns a *new* table; inputs are never mutated.
Row coordinates are **body** indexes (0 = first row under the header), which
match the row numbers of the QTableWidget, while column indexes are shared by
the header and body.
"""

from __future__ import annotations

import csv
import io
import math
import re
from typing import Callable, Iterable

Rows = list[list[str]]
Cell = tuple[int, int]


# --------------------------------------------------------------------- helpers
def copy_rows(rows: Rows) -> Rows:
    return [list(row) for row in rows]


def width(rows: Rows) -> int:
    return len(rows[0]) if rows else 0


def body_count(rows: Rows) -> int:
    return max(0, len(rows) - 1)


def unique_name(existing: Iterable[str], base: str) -> str:
    taken = {name.casefold() for name in existing}
    if base.casefold() not in taken:
        return base
    number = 2
    while f"{base} {number}".casefold() in taken:
        number += 1
    return f"{base} {number}"


def _new_column_name(headers: list[str]) -> str:
    return unique_name(headers, f"Column {len(headers) + 1}")


def _unique_headers(names: list[str]) -> list[str]:
    result: list[str] = []
    for index, name in enumerate(names):
        name = name.strip() or f"Column {index + 1}"
        result.append(unique_name(result, name))
    return result


def bounding_box(cells: Iterable[Cell]) -> tuple[int, int, int, int] | None:
    cells = list(cells)
    if not cells:
        return None
    rows = [r for r, _ in cells]
    cols = [c for _, c in cells]
    return min(rows), min(cols), max(rows), max(cols)


def _ensure_size(rows: Rows, body_rows: int, columns: int) -> Rows:
    """Grow the table (never shrink) to at least the given body rows / columns."""
    result = copy_rows(rows) if rows else [[]]
    while width(result) < columns:
        name = _new_column_name(result[0])
        result[0].append(name)
        for row in result[1:]:
            row.append("")
    while body_count(result) < body_rows:
        result.append([""] * width(result))
    return result


# ------------------------------------------------------------------- clipboard
def _tsv(block: Rows) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, dialect="excel-tab", lineterminator="\n")
    writer.writerows(block)
    return buffer.getvalue().removesuffix("\n")


def to_tsv(rows: Rows, top: int, left: int, bottom: int, right: int) -> str:
    """Serialize a body block as tab-separated text, quoting like spreadsheets do."""
    return _tsv([rows[r + 1][left:right + 1] for r in range(top, bottom + 1)])


def extract_columns(rows: Rows, columns: Iterable[int]) -> Rows:
    """Whole columns, column-major: one ``[header, *values]`` list per column."""
    return [[row[c] for row in rows] for c in sorted(set(columns))]


def columns_to_tsv(rows: Rows, columns: Iterable[int]) -> str:
    """Whole columns as text, header row first, for pasting into other spreadsheets."""
    picked = sorted(set(columns))
    return _tsv([[row[c] for c in picked] for row in rows])


def rows_to_tsv(rows: Rows, indexes: Iterable[int]) -> str:
    """Whole body rows as text (no header), for pasting into other spreadsheets."""
    return _tsv([rows[i + 1] for i in sorted(set(indexes))])


def insert_row_block(rows: Rows, at: int, block: Rows) -> Rows:
    """Insert ``block`` as whole rows above body row ``at``, starting in the first column.

    Short rows are padded with blanks; a wider block adds columns at the end.
    """
    block = [[str(value) for value in row] for row in block]
    result = _ensure_size(rows, 0, max((len(row) for row in block), default=0))
    at = max(0, min(at, body_count(result)))
    size = width(result)
    result[at + 1:at + 1] = [row + [""] * (size - len(row)) for row in block]
    return result


def blank_rows(rows: Rows, at: int, count: int) -> bool:
    """True when body rows ``at`` .. ``at + count - 1`` all exist and are empty."""
    return count > 0 and 0 <= at and at + count <= body_count(rows) and all(
        not str(cell).strip() for row in rows[at + 1:at + 1 + count] for cell in row)


def insert_columns(rows: Rows, at: int, columns: Rows) -> Rows:
    """Insert whole columns (``[header, *values]`` each) before column ``at``.

    Names that already exist get a numeric suffix; the table grows if a pasted
    column is longer than the table, and shorter columns are padded with blanks.
    """
    columns = [[str(value) for value in column] or [""] for column in columns]
    if not columns:
        return copy_rows(rows)
    result = _ensure_size(rows, max(len(column) for column in columns) - 1, 0)
    at = max(0, min(at, width(result)))
    names: list[str] = []
    for offset, column in enumerate(columns):
        base = column[0].strip() or f"Column {at + offset + 1}"
        names.append(unique_name([*result[0], *names], base))
    result[0][at:at] = names
    for r in range(1, len(result)):
        result[r][at:at] = [column[r] if r < len(column) else "" for column in columns]
    return result


def parse_tsv(text: str) -> Rows:
    """Parse clipboard text from a spreadsheet (or plain text) into a block."""
    if text.endswith("\r\n"):
        text = text[:-2]
    elif text.endswith("\n"):
        text = text[:-1]
    if "\t" not in text and "\n" not in text and "\r" not in text:
        return [[text]]
    block = [row for row in csv.reader(io.StringIO(text), dialect="excel-tab")]
    block = block or [[""]]
    columns = max(len(row) for row in block)
    return [row + [""] * (columns - len(row)) for row in block]


def paste_block(rows: Rows, top: int, left: int, block: Rows) -> Rows:
    """Write ``block`` with its top-left corner at (top, left), growing the table."""
    if not block:
        return copy_rows(rows)
    block_width = max(len(row) for row in block)
    result = _ensure_size(rows, top + len(block), left + block_width)
    for dr, values in enumerate(block):
        for dc, value in enumerate(values):
            result[top + dr + 1][left + dc] = value
    return result


def set_cells(rows: Rows, cells: Iterable[Cell], value: str) -> Rows:
    result = copy_rows(rows)
    for r, c in cells:
        result[r + 1][c] = value
    return result


def clear_cells(rows: Rows, cells: Iterable[Cell]) -> Rows:
    return set_cells(rows, cells, "")


def transform_cells(rows: Rows, cells: Iterable[Cell], func: Callable[[str], str]) -> tuple[Rows, int]:
    result = copy_rows(rows)
    changed = 0
    for r, c in cells:
        new = func(result[r + 1][c])
        if new != result[r + 1][c]:
            result[r + 1][c] = new
            changed += 1
    return result, changed


TEXT_TRANSFORMS: dict[str, Callable[[str], str]] = {
    "trim": lambda s: re.sub(r"\s+", " ", s).strip(),
    "upper": str.upper,
    "lower": str.lower,
    "title": lambda s: s.title(),
}


# ------------------------------------------------------------------------ rows
def insert_rows(rows: Rows, at: int, count: int = 1) -> Rows:
    result = copy_rows(rows)
    at = max(0, min(at, body_count(result)))
    for _ in range(count):
        result.insert(at + 1, [""] * width(result))
    return result


def delete_rows(rows: Rows, indexes: Iterable[int]) -> Rows:
    doomed = set(indexes)
    return [list(rows[0]), *[list(row) for i, row in enumerate(rows[1:]) if i not in doomed]]


# Origins: for each row/column of an edited table, the index it had before the
# edit, or None for one the edit added. The window uses them to keep each cell's
# PDF source, row type and formula with the cell when rows or columns move.
def origin_after_insert(count: int, at: int, added: int = 1) -> list[int | None]:
    at = max(0, min(at, count))
    return [*range(at), *([None] * added), *range(at, count)]


def origin_after_delete(count: int, indexes: Iterable[int]) -> list[int]:
    doomed = set(indexes)
    return [i for i in range(count) if i not in doomed]


def origin_after_growth(count: int, new_count: int) -> list[int | None]:
    """A table that only grew at the end (paste past the last row or column)."""
    return [*range(count), *([None] * max(0, new_count - count))]


def duplicate_rows(rows: Rows, indexes: Iterable[int]) -> tuple[Rows, list[int]]:
    """Insert copies of the given rows after the last of them; return the copies' indexes."""
    picked = sorted(set(indexes))
    if not picked:
        return copy_rows(rows), []
    result = copy_rows(rows)
    copies = [list(rows[i + 1]) for i in picked]
    insert_at = picked[-1] + 1
    result[insert_at + 1:insert_at + 1] = copies
    return result, list(range(insert_at, insert_at + len(copies)))


def move_order(count: int, indexes: Iterable[int], delta: int) -> list[int]:
    """The old body index at each position after ``move_rows`` (unchanged if it cannot move)."""
    picked = sorted(set(indexes))
    order = list(range(count))
    if not picked or delta not in (-1, 1):
        return order
    if (delta < 0 and picked[0] == 0) or (delta > 0 and picked[-1] == count - 1):
        return order
    for i in (picked if delta < 0 else reversed(picked)):
        order[i], order[i + delta] = order[i + delta], order[i]
    return order


def move_rows(rows: Rows, indexes: Iterable[int], delta: int) -> tuple[Rows, list[int]]:
    """Move the given rows one step up (-1) or down (+1); return their new indexes."""
    picked = sorted(set(indexes))
    order = move_order(body_count(rows), picked, delta)
    if order == list(range(body_count(rows))):
        return copy_rows(rows), picked
    return [list(rows[0]), *[list(rows[i + 1]) for i in order]], [i + delta for i in picked]


def unique_row_indexes(rows: Rows) -> list[int]:
    """Body rows kept by ``remove_duplicate_rows`` (the first of each set of equal rows)."""
    seen: set[tuple[str, ...]] = set()
    kept = []
    for index, row in enumerate(rows[1:]):
        key = tuple(cell.strip() for cell in row)
        if key not in seen:
            seen.add(key)
            kept.append(index)
    return kept


def remove_duplicate_rows(rows: Rows) -> tuple[Rows, int]:
    kept = unique_row_indexes(rows)
    return [list(rows[0]), *[list(rows[i + 1]) for i in kept]], body_count(rows) - len(kept)


def nonempty_row_indexes(rows: Rows) -> list[int]:
    return [index for index, row in enumerate(rows[1:]) if any(cell.strip() for cell in row)]


def remove_empty_rows(rows: Rows) -> tuple[Rows, int]:
    kept = nonempty_row_indexes(rows)
    return [list(rows[0]), *[list(rows[i + 1]) for i in kept]], body_count(rows) - len(kept)


# --------------------------------------------------------------------- columns
def insert_column(rows: Rows, at: int, name: str | None = None) -> Rows:
    result = copy_rows(rows)
    at = max(0, min(at, width(result)))
    result[0].insert(at, name or _new_column_name(result[0]))
    for row in result[1:]:
        row.insert(at, "")
    return result


def delete_columns(rows: Rows, indexes: Iterable[int]) -> Rows:
    doomed = set(indexes)
    if len(doomed) >= width(rows):
        raise ValueError("A table needs at least one column.")
    return [[cell for c, cell in enumerate(row) if c not in doomed] for row in rows]


def move_column(rows: Rows, index: int, delta: int) -> tuple[Rows, int]:
    target = index + delta
    if not 0 <= index < width(rows) or not 0 <= target < width(rows):
        return copy_rows(rows), index
    result = copy_rows(rows)
    for row in result:
        row[index], row[target] = row[target], row[index]
    return result, target


def rename_column(rows: Rows, index: int, name: str) -> Rows:
    result = copy_rows(rows)
    others = [h for i, h in enumerate(result[0]) if i != index]
    result[0][index] = unique_name(others, name.strip() or f"Column {index + 1}")
    return result


def promote_row_to_header(rows: Rows, index: int) -> Rows:
    """Use a body row as the header (common after PDF extraction: headers 0,1,2…)."""
    headers = _unique_headers(list(rows[index + 1]))
    return [headers, *[list(row) for i, row in enumerate(rows[1:]) if i != index]]


def demote_header(rows: Rows) -> Rows:
    headers = [f"Column {i + 1}" for i in range(width(rows))]
    return [headers, *copy_rows(rows)]


# ------------------------------------------------------------------ sort & fill
_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


def parse_number(text: str) -> float | None:
    """Parse '1,234.5', '$12', '(7)', '45%' and plain numbers; None otherwise."""
    value = text.strip()
    if not value:
        return None
    negative = value.startswith("(") and value.endswith(")")
    if negative:
        value = value[1:-1].strip()
    percent = value.endswith("%")
    value = value.rstrip("%").replace(",", "").replace("$", "").replace("€", "").replace("£", "").strip()
    if not _NUMBER.match(value):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    if percent:
        number /= 100
    return -number if negative else number


def _sort_key(text: str):
    number = parse_number(text)
    if number is not None:
        return (0, number, "")
    return (1, 0.0, text.strip().casefold())


def sort_order(rows: Rows, column: int, descending: bool = False) -> list[int]:
    """The old body index at each position after ``sort_rows``."""
    body = rows[1:]
    filled = [i for i, row in enumerate(body) if row[column].strip()]
    blank = [i for i, row in enumerate(body) if not row[column].strip()]
    filled.sort(key=lambda i: _sort_key(body[i][column]), reverse=descending)
    return filled + blank


def sort_rows(rows: Rows, column: int, descending: bool = False) -> Rows:
    """Stable sort by a column; numbers before text, blanks always last."""
    return [list(rows[0]), *[list(rows[i + 1]) for i in sort_order(rows, column, descending)]]


def fill_down(rows: Rows, top: int, left: int, bottom: int, right: int) -> Rows:
    """Copy the top row of the block down; a one-row block copies the row above it."""
    result = copy_rows(rows)
    source = top if bottom > top else top - 1
    if source < 0:
        return result
    for r in range(source + 1, bottom + 1):
        for c in range(left, right + 1):
            result[r + 1][c] = result[source + 1][c]
    return result


def fill_right(rows: Rows, top: int, left: int, bottom: int, right: int) -> Rows:
    """Copy the left column of the block right; a one-column block copies its left neighbour."""
    result = copy_rows(rows)
    source = left if right > left else left - 1
    if source < 0:
        return result
    for r in range(top, bottom + 1):
        for c in range(source + 1, right + 1):
            result[r + 1][c] = result[r + 1][source]
    return result


# ------------------------------------------------------------- find & replace
def _matcher(query: str, case_sensitive: bool, whole_cell: bool) -> re.Pattern[str]:
    pattern = re.escape(query)
    if whole_cell:
        pattern = rf"^\s*{pattern}\s*$"
    return re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)


def find_cells(rows: Rows, query: str, case_sensitive: bool = False, whole_cell: bool = False) -> list[Cell]:
    if not query:
        return []
    matcher = _matcher(query, case_sensitive, whole_cell)
    return [
        (r, c)
        for r, row in enumerate(rows[1:])
        for c, cell in enumerate(row)
        if matcher.search(cell)
    ]


def replace_in_cells(
    rows: Rows,
    cells: Iterable[Cell],
    query: str,
    replacement: str,
    case_sensitive: bool = False,
    whole_cell: bool = False,
) -> tuple[Rows, int]:
    """Replace every occurrence of ``query`` in the given cells; return (rows, cells changed)."""
    if not query:
        return copy_rows(rows), 0
    matcher = _matcher(query, case_sensitive, whole_cell)
    result = copy_rows(rows)
    changed = 0
    for r, c in cells:
        old = result[r + 1][c]
        new = replacement if whole_cell and matcher.search(old) else matcher.sub(lambda _m: replacement, old)
        if new != old:
            result[r + 1][c] = new
            changed += 1
    return result, changed


# ------------------------------------------------------------------ statistics
def selection_stats(values: Iterable[str]) -> dict[str, float | int] | None:
    """Spreadsheet-style status bar numbers for the selected cells."""
    values = list(values)
    filled = [v for v in values if v.strip()]
    numbers = [n for n in (parse_number(v) for v in filled) if n is not None]
    stats: dict[str, float | int] = {"cells": len(values), "count": len(filled), "numeric": len(numbers)}
    if numbers:
        total = math.fsum(numbers)
        stats.update(sum=total, average=total / len(numbers), min=min(numbers), max=max(numbers))
    return stats


def format_number(value: float) -> str:
    if value == int(value) and abs(value) < 1e15:
        return f"{int(value):,}"
    return f"{value:,.4f}".rstrip("0").rstrip(".")
