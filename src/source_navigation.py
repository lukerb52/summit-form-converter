"""Spatial PDF-to-cell lookup using saved extraction provenance, never text guesses."""
import math

_GENERATED = {'record_id', 'page', 'grid_row', 'grid_column', 'review', 'line', 'line_number'}
_GENERATED_LABELS = {'record id', 'page', 'grid row', 'grid column', 'review', 'line', 'line number'}


def source_cell_at(bundle, page, x, y, active_sheet=None, tolerance=2):
    """Return (sheet, zero-based table row, column, source), or None.

    ``page`` is zero-based; provenance pages are one-based. Prefer real fields
    over raw evidence rows, exact hits over nearby hits, then smaller regions.
    Repeated provenance attached to generated IDs/review notes is not a cell
    link. Grid row/column labels currently share the quantity's source box, so
    they must not steal the click from the actual value.
    """
    if not isinstance(bundle, dict):
        return None
    if type(page) is not int or page < 0:
        return None
    try:
        x, y = float(x), float(y)
        if not math.isfinite(x) or not math.isfinite(y):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    candidates = []
    for sheet, sources in bundle.get('sources', {}).items():
        rows = bundle.get('sheets', {}).get(sheet, [])
        if not rows or not isinstance(sources, list):
            continue
        headers = rows[0]
        schema = bundle.get('schemas', {}).get(sheet, [])
        raw = sheet.casefold() == 'raw extraction'
        for r, source_row in enumerate(sources):
            if r + 1 >= len(rows) or not isinstance(source_row, list):
                continue
            values = rows[r + 1]
            for c, source in enumerate(source_row):
                if c >= len(values) or c >= len(headers) or not isinstance(source, dict):
                    continue
                field = schema[c].get('id', '') if c < len(schema) and isinstance(schema[c], dict) else ''
                label = str(headers[c]).strip().casefold()
                if field in _GENERATED or label in _GENERATED_LABELS:
                    continue
                grid = str(source.get('rule_id', '')).startswith('grid')
                shared_grid_box = grid and not str(source.get('rule_id', '')).endswith(('.row_label', '.column_label'))
                if shared_grid_box and (field in {'row_label', 'column_label'} or label in {'row label (raw)', 'column label (raw)'}):
                    continue
                try:
                    p = float(source['page'])
                    if not math.isfinite(p) or p != page + 1:
                        continue
                    x0, top, x1, bottom = map(float, source['bbox'])
                    if not all(math.isfinite(v) for v in (x0, top, x1, bottom)) or x1 <= x0 or bottom <= top:
                        continue
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
                dx = max(x0 - x, 0, x - x1)
                dy = max(top - y, 0, y - bottom)
                if dx > tolerance or dy > tolerance:
                    continue
                # Do not select a blank/removed cell through stale source data.
                value = str(values[c]).strip()
                if not value:
                    continue
                exact = dx == 0 and dy == 0
                area = (x1 - x0) * (bottom - top)
                evidence = ' '.join(str(source.get('raw_text', source.get('text', ''))).split())
                matches = ' '.join(value.split()) == evidence
                is_value = field in {'value', 'row_label', 'column_label'} or label in {'value', 'value (raw)'}
                rank = (not exact, raw, dx * dx + dy * dy, area,
                        not is_value, not matches, sheet != active_sheet, r, c, sheet)
                candidates.append((rank, (sheet, r, c, source)))
    return min(candidates, key=lambda hit: hit[0])[1] if candidates else None
