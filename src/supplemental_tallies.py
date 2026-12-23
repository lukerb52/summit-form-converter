"""Detail-sheet extraction for repeated OCR tally grids (PDF point coordinates).

A tally page holds several subtables. Each one starts at a printed bundle label
and ends at the next label in the same horizontal lane. Within a block the grid
is located from its own structure: a header line (when OCR read it), aligned
data rows that start with a length, and a board-feet column at the right edge.
Column positions come from the header when it is legible and from the data rows
when it is not, so a garbled header no longer discards the whole block.
"""
from bisect import bisect_right
import re
import statistics

from contentpacks import search
import packengine as engine


_COLUMNS = (('page', 'Page'), ('bundle_id', 'Printed bundle ID'),
            ('length', 'Length'), ('grade', 'Grade'), ('width', 'Width'),
            ('cell_raw', 'Width cell (raw)'), ('bf', 'BF'),
            ('header_raw', 'Grid header (raw)'), ('row_raw', 'Grid row (raw)'),
            ('review', 'Review'))

_WIDTH = re.compile(r'(\d{1,2})["″”\'’]?')
_GRADE = re.compile(r'[A-Z][A-Z0-9#&/+-]{0,7}')


def _anchors(group, pattern, deadline):
    """Map label matches to word indices, including a second label on one line."""
    line = engine.text(group)
    ends, end = [], -1
    for word in group:
        end += 1 + len(word['text'])
        ends.append(end)
    pos = 0
    while pos < len(line):
        engine._deadline(deadline)
        match = search(pattern, line[pos:])
        if not match:
            break
        if not match[0]:
            raise ValueError('Bundle label must not match empty text')
        start, stop = pos + match.start(), pos + match.end()
        yield bisect_right(ends, start), stop, match[1] if match.re.groups else None
        pos = stop


def _printed_totals(lines):
    """Pieces and board feet printed beside the label (e.g. 'Pieces: 80  BFT 1026')."""
    text = ' '.join(engine.text(g) for g in lines)
    pieces = re.search(r'(?i)Pi[ec]{1,2}es\W*(\d{1,5})\b', text)
    bft = re.search(r'(?i)\bB\s?F\s?T\W*(\d{1,6})\b', text)
    return (int(pieces[1]) if pieces else None, int(bft[1]) if bft else None)


def _centre(w):
    return (w['x0'] + w['x1']) / 2


def _is_data(group, length_x):
    """A data row: first word a 1-2 digit length near the length column, with values."""
    if len(group) < 3:
        return False
    first = group[0]
    if not re.fullmatch(r'\d{1,2}', first['text']):
        return False
    if sum(w['text'].isdigit() for w in group[1:]) < 2:
        return False  # a garbled header such as '5 R ¢ RN, ...' is not a row
    return length_x is None or abs(first['x0'] - length_x) <= 12


def _layout(header, data):
    """Return (length_x, grade_x or None, bf_x, width columns [(x, label or None)])."""
    if header:
        length = next((w for w in header if re.fullmatch(r'(?i)l[eo][nm]?g\w*', w['text'])), header[0])
        grade = next((w for w in header if re.fullmatch(r'(?i)grade\w*', w['text'])), None)
        bf = next((w for w in reversed(header) if re.fullmatch(r'(?i)b\s?f\s?t?\.?|bt|bit', w['text'])), None)
    else:
        length = grade = bf = None
    starts = [g[0]['x0'] for g in data]
    # Data rows are more reliable than a header OCR may have garbled.
    length_x = statistics.median(starts) if starts else (length['x0'] if length else None)
    ends = [_centre(g[-1]) for g in data if len(g) > 1 and g[-1]['text'].isdigit()]
    bf_x = _centre(bf) if bf else (statistics.median(ends) if ends else None)
    grade_x = None
    grades = [_centre(g[1]) for g in data if len(g) > 1 and _GRADE.fullmatch(g[1]['text'])]
    if len(grades) * 2 >= max(1, len(data)):
        grade_x = statistics.median(grades)
    elif grade:
        grade_x = _centre(grade)
    # Width columns: header labels between the grade (or length) and BF columns.
    left = (grade_x if grade_x is not None else (length_x or 0)) + 14
    right = (bf_x if bf_x is not None else 1e9) - 14
    columns = []
    for w in header or []:
        if left < _centre(w) < right:
            match = _WIDTH.fullmatch(w['text'])
            if re.fullmatch(r'(?i)[i1l]?d', w['text']):
                continue  # the printed 'ID' beside Grade, not a width
            columns.append((_centre(w), f'{int(match[1])}"' if match else None))
    columns = _infer_widths(columns)
    if not any(label for _, label in columns) and len(columns) < 2:
        # Header unreadable: take positions from the data cells instead.
        xs = sorted(_centre(w) for g in data for w in g[1:]
                    if left < _centre(w) < right and w['text'].isdigit())
        clusters = []
        for x in xs:
            if clusters and x - clusters[-1][-1] <= 10:
                clusters[-1].append(x)
            else:
                clusters.append([x])
        columns = [(statistics.median(c), None) for c in clusters if len(c) * 3 >= max(1, len(data))]
    return length_x, grade_x, bf_x, columns


def _infer_widths(columns):
    """Fill garbled width labels when the readable ones count up one inch per column.

    Tally widths are printed in ascending inches, one column per inch. If every
    legible label fits a single run (first width + column index), an unreadable
    label between them is that run's value; otherwise the gap is left unlabeled.
    """
    known = [(i, int(label.rstrip('"'))) for i, (_, label) in enumerate(columns) if label]
    if len(known) < 2:
        return columns
    starts = {value - i for i, value in known}
    if len(starts) != 1:
        return columns
    start = starts.pop()
    return [(x, label or f'{start + i}"') for i, (x, label) in enumerate(columns)]


def _nearest(columns, x, limit=16):
    best = min(columns, key=lambda c: abs(c[0] - x), default=None)
    return best if best is not None and abs(best[0] - x) <= limit else None


def _merge_fragments(body):
    """Join a line of loose cells that OCR split off just above the row it belongs to.

    Tesseract sometimes reads a few digits a few points higher than the rest of
    their row (e.g. '128' then '7 FAS 5 18 2 1'). A fragment with no length and
    no label words, within 12 points of the next line, is folded into that line.
    """
    merged = []
    k = 0
    while k < len(body):
        line = body[k]
        nxt = body[k + 1] if k + 1 < len(body) else None
        # A fragment sits well right of the length column; a short number there is a
        # count that slipped upward, not the start of a new row.
        loose = (nxt is not None and line[0]['x0'] > nxt[0]['x0'] + 30
                 and all(not re.search('[a-z]{3}', w['text']) for w in line)
                 and nxt[0]['top'] - line[0]['top'] <= 12)
        if loose:
            merged.append(sorted([*nxt, *(w for w in line if re.search(r'\d', w['text']))],
                                 key=lambda w: w['x0']))
            k += 2
        else:
            merged.append(line)
            k += 1
    return merged


def _label_fields(lines):
    """Header fields printed beside a bundle label, read tolerantly from OCR text."""
    text = ' '.join(engine.text(g) for g in lines)

    def field(pattern, value=r'([A-Za-z0-9/#&+.-]+)'):
        match = re.search(pattern + r'\W{0,3}' + value, text)
        return match[1].strip('.,;:') if match else ''

    return {'sort_code': field(r'(?i)S[o0]rt\s*C[o0]de'),
            'species': field(r'(?i)Spec[il1]es'),
            'thickness': field(r'(?i)Th[il1]ckness', r'(\d{1,2}\s?/\s?\d{1,2})').replace(' ', ''),
            'grade': field(r'(?i)(?<![a-z])Grade(?![a-z ]*[il1]d)'),
            'inspector': _initials(text)}


def _initials(text):
    """Inspector initials, or '' when OCR dropped them (never the next printed label)."""
    match = re.search(r'(?i)[il1]nspect[o0]r\W{0,3}([A-Z]{1,4})\b', text)
    if not match or match[1].casefold() in {'sort', 'code', 'pie', 'bft'}:
        return ''
    return match[1] if match[1].isupper() else ''


def tally_tables(pages, config, deadline, primary_ids):
    """Read every bundle tally as its own table; returns (tables, pages used).

    Each table carries the printed header (sort code, species, thickness, grade,
    inspector, pieces, board feet) and a grid laid out as printed: a header row
    of Length, Grade and each width, then one row per length with its counts
    under the matching width and the row's board feet at the end.
    """
    tables = []
    used = _walk(pages, config, deadline, primary_ids, tables)
    return tables, used


def tally_sheet(pages, config, deadline, primary_ids):
    """Long-form sheet of every observed cell (kept for API compatibility)."""
    tables, used = tally_tables(pages, config, deadline, primary_ids)
    rows = [r for t in tables for r in t['long_rows']]
    origins = [o for t in tables for o in t['long_origins']]
    return [dict(id=k, label=v, type='text') for k, v in _COLUMNS], rows, origins, used


def _walk(pages, config, deadline, primary_ids, tables):
    """Find each bundle block on each tally page and append its table."""
    engine._deadline(deadline)
    engine._check_pages(pages)
    known = {str(value) for value in primary_ids}
    rows, origins, used = [], [], set()
    count = 0
    previous = False
    for number, page in enumerate(pages, 1):
        engine._deadline(deadline)
        groups = engine.lines(page['words'])
        blocks, cuts, headed = [], set(), False
        for i, group in enumerate(groups):
            line = engine.text(group)
            if re.search(r'(?i)multiple\s+bund[li]e\s+tally', line):
                headed = True
            hits = list(_anchors(group, config['bundle_pattern'], deadline))
            for n, (j, stop, captured) in enumerate(hits):
                # The grid can extend a little left of its indented bundle label.
                if n and j:
                    cuts.add((group[j-1]['x1'] + group[j]['x0']) / 2)
                end = hits[n+1][0] if n+1 < len(hits) else len(group)
                remainder = line[stop:len(engine.text(group[:end]))]
                match = re.match(r'[\s:;.,\-\'"`’]*([0-9]+)\b', remainder)
                bundle = captured or (match[1] if match else '')
                blocks.append((i, group[j]['x0'], bundle, group[j:end]))
        if not blocks:
            previous = False
            continue
        cuts = sorted(cuts)
        lanes = {}
        for i, x, bundle, label in blocks:
            lanes.setdefault(bisect_right(cuts, x), []).append((i, bundle, label))
        # Partition once so adjacent blocks never borrow their neighbour's cells.
        contents = {lane: {} for lane in lanes}
        for i, group in enumerate(groups):
            for w in group:
                lane = bisect_right(cuts, _centre(w))
                if lane in contents:
                    contents[lane].setdefault(i, []).append(w)
        candidates = []
        for lane, starts in lanes.items():
            for n, (i, bundle, label) in enumerate(starts):
                end = starts[n+1][0] if n+1 < len(starts) else len(groups)
                body = []
                for k in range(i+1, end):
                    engine._deadline(deadline)
                    g = contents[lane].get(k)
                    if not g:
                        continue
                    if g[0]['top'] - (body[-1] if body else label)[0]['top'] > 38:
                        break  # footer / unrelated region
                    body.append(sorted(g, key=lambda w: w['x0']))
                candidates.append((bundle, label, _merge_fragments(body)))
        recognized = headed or previous or any(
            any(search(config['grid_pattern'], engine.text(g)) for g in body) for _, _, body in candidates)
        previous = recognized
        if not recognized:
            continue
        for bundle, label, body in candidates:
            table = _emit_block(number, bundle, label, body, config, known, deadline)
            count += len(table['long_rows'])
            if count > engine.MAX_DETAIL_ROWS:
                raise ValueError('Tally exceeds detail row limit')
            tables.append(table)
            used.add(number)
    return used


def _emit_block(number, bundle, label, body, config, known, deadline):
    """One subtable: locate header and data rows, assign cells to columns, reconcile."""
    rows, origins = [], []
    issues = []
    if not bundle or bundle not in known:
        issues.append('Printed ID missing or not matched to primary records')
    header_index = next((k for k, g in enumerate(body)
                         if search(config['grid_pattern'], engine.text(g))), None)
    labels = body[:header_index] if header_index is not None else []
    header = body[header_index] if header_index is not None else []
    after = body[header_index + 1:] if header_index is not None else body
    # Data rows start with a length; anything else (stray marks, footers) is skipped.
    data = [g for g in after if _is_data(g, None)]
    if header_index is None:
        # Header not recognized: the line just before the first data row, if any.
        first = next((k for k, g in enumerate(body) if _is_data(g, None)), None)
        if first:
            header, labels = body[first - 1], body[:first - 1]
            data = [g for g in body[first:] if _is_data(g, None)]
        issues.append('Grid header not recognized; columns taken from the data rows')
    pieces, printed_bf = _printed_totals([label, *labels])
    length_x, grade_x, bf_x, columns = _layout(header, data)
    data = [g for g in data if _is_data(g, length_x)]
    bs = engine.source(label, number)
    hs = engine.source(header, number) or bs
    if not data:
        issues.append('No grid rows recognized')
    bf_sum, cell_sum, bf_ok = 0, 0, True
    block_rows = []
    for group in data or [[]]:
        engine._deadline(deadline)
        length = group[0] if group else None
        rest = group[1:]
        grade = None
        if rest and grade_x is not None and _GRADE.fullmatch(rest[0]['text']) and \
                abs(_centre(rest[0]) - grade_x) <= 20:
            grade, rest = rest[0], rest[1:]
        bf = None
        if rest and rest[-1]['text'].isdigit() and (bf_x is None or abs(_centre(rest[-1]) - bf_x) <= 20):
            bf, rest = rest[-1], rest[:-1]
        if bf:
            bf_sum += int(bf['text'])
        else:
            bf_ok = False
        rs = engine.source(group, number) or hs
        axis_sources = [engine.source([w], number) if w else rs for w in (length, grade, bf)]
        cells = [w for w in rest if w['text'].strip('.-|~:')] or [None]
        for cell in cells:
            problems = list(issues)
            if not (length and bf):
                problems.append('Verify missing length or BF')
            column = _nearest(columns, _centre(cell)) if cell else None
            width = column[1] if column else None
            if cell and cell['text'].isdigit():
                cell_sum += int(cell['text'])
            if cell and (not width or not cell['text'].isdigit()):
                problems.append('Verify width or raw count')
            block_rows.append(([str(number), bundle, length['text'] if length else '',
                                grade['text'] if grade else '', width or '',
                                cell['text'] if cell else '', bf['text'] if bf else '',
                                engine.text(header), engine.text(group)],
                               [rs, bs, *axis_sources[:2],
                                engine.source([cell], number) if cell else rs,
                                engine.source([cell], number) if cell else rs,
                                axis_sources[2], hs, rs], problems,
                               (id(group), length, grade, bf, column, cell)))
    # Reconcile against what the bundle label prints. A match confirms the rows;
    # a mismatch is flagged on every row of the block rather than "corrected".
    block_issue = []
    if printed_bf is not None and data:
        if bf_ok and bf_sum == printed_bf:
            block_issue = []
        else:
            block_issue = [f'Row BF total {bf_sum if bf_ok else "incomplete"} differs from printed BFT {printed_bf}']
    if pieces is not None and data and cell_sum != pieces:
        block_issue.append(f'Width counts total {cell_sum} differ from printed pieces {pieces}')
    reconciled = printed_bf is not None and bf_ok and bf_sum == printed_bf and \
        (pieces is None or cell_sum == pieces)
    final = []
    for values, sources, problems, placement in block_rows:
        if reconciled:
            # The printed totals agree with every row: per-cell doubts are resolved.
            problems = [p for p in problems if p not in ('Verify width or raw count',)
                        and not p.startswith('Grid header not recognized')]
        review = '; '.join(problems + block_issue)
        rows.append([*values, review])
        origins.append([*sources, dict(sources[-1], issues=problems + block_issue)])
        final.append((placement, problems + block_issue, sources))
    fields = _label_fields([label, *labels])
    return dict(page=number, bundle_id=bundle, fields=fields, pieces=pieces, board_feet=printed_bf,
                label_source=bs, grid=_printed_grid(columns, final, hs, grade_x is not None),
                issues=block_issue + [i for i in issues if i.startswith('Printed ID')],
                reconciled=reconciled, long_rows=rows, long_origins=origins)


def _printed_grid(columns, cells, header_source, has_grade):
    """Rebuild the tally as printed: Length | Grade | widths... | BF, one row per length."""
    widths = [label or f'Width {n}' for n, (_, label) in enumerate(columns, 1)]
    header = ['Length', *(['Grade'] if has_grade else []), *widths, 'BF']
    offset = 2 if has_grade else 1
    rows, order = {}, []
    for (key, length, grade, bf, column, cell), issues, sources in cells:
        if key not in rows:
            values = [''] * len(header)
            row_sources = [None] * len(header)
            values[0] = length['text'] if length else ''
            row_sources[0] = sources[2]
            if has_grade:
                values[1] = grade['text'] if grade else ''
                row_sources[1] = sources[3]
            values[-1] = bf['text'] if bf else ''
            row_sources[-1] = sources[6]
            rows[key] = [values, row_sources, []]
            order.append(key)
        values, row_sources, row_issues = rows[key]
        row_issues.extend(i for i in issues if i not in row_issues)
        if cell is None:
            continue
        if column is not None:
            index = offset + columns.index(column)
            values[index] = (values[index] + ' ' + cell['text']).strip()
            row_sources[index] = dict(sources[4], issues=issues)
        else:
            # A count that fits no printed width column is kept, never dropped.
            row_issues.append(f"Unplaced count {cell['text']}: verify its width")
    body = []
    for key in order:
        values, row_sources, row_issues = rows[key]
        body.append(dict(values=values, sources=row_sources, issues=row_issues))
    return dict(header=header, header_source=header_source, rows=body)
