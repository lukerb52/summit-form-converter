"""Bounded, data-only document-rule interpreter. No supplier rules live here.

Packs provide recognition, fields, output schemas, validation and grid markers.
All page coordinates use PDF points from a top-left origin. Parsed and normalized
values never replace source text. Source PDF loading remains optional.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import re
from statistics import median
import time

from contentpacks import Pack, list_packs, load_pack, search

RAW_HEADERS = ['Page', 'x0', 'Top', 'x1', 'Bottom', 'Text']
# Always the last sheet: every pack and profile sheet comes before it.
RAW_SHEET = 'Raw extraction'
MAX_PAGES = 1000
MAX_WORDS = 30000
MAX_DETAIL_ROWS = 200000
MAX_DOCUMENT_WORDS = 500000
MAX_PAGE_TEXT = 2 * 1024 * 1024
RULE_BUDGET = 30


def lines(words, tolerance=3):
    groups = []
    for word in sorted(words, key=lambda w: (w['top'], w['x0'])):
        current = groups[-1] if groups else []
        middle = len(current) // 2
        # Appends are top-sorted, so the exact median needs no repeated sort.
        reference = (current[middle]['top'] if len(current) % 2 else
                     (current[middle - 1]['top'] + current[middle]['top']) / 2) if current else 0
        if not groups or abs(word['top'] - reference) > tolerance:
            groups.append([word])
        else:
            groups[-1].append(word)
    return [sorted(group, key=lambda w: w['x0']) for group in groups]


def text(words):
    return ' '.join(w['text'] for w in words)


def source(words, page, issues=()):
    if not words:
        return None
    confidences = [w['confidence'] for w in words if isinstance(w.get('confidence'), (float, int))]
    fallback = [w['ocr_fallback'] for w in words if w.get('ocr_fallback')]
    if fallback:
        issues = [*issues, f'Read by {fallback[0]}; unverified, compare with the original scan']
    alternatives = [f"{w['text']!r}→{w['ocr_alternative']!r}" for w in words if w.get('ocr_alternative')]
    if alternatives:
        issues = [*issues, 'OCR engines disagree (Tesseract→Florence-2): '
                  + ', '.join(alternatives) + '; compare with the original scan']
    return {'page': page, 'bbox': [min(w['x0'] for w in words), min(w['top'] for w in words),
                                  max(w['x1'] for w in words), max(w['bottom'] for w in words)],
            'text': text(words), 'issues': list(issues),
            **({'confidence': min(confidences)} if confidences else {})}


def pack_metadata(pack):
    return {key: getattr(pack, key) for key in ('id', 'version', 'name', 'digest')}


def _check_pages(pages):
    if not isinstance(pages, list) or len(pages) > MAX_PAGES:
        raise ValueError(f'Document must have at most {MAX_PAGES} pages')
    total_words = 0
    for page in pages:
        if not isinstance(page, dict):
            raise ValueError('Each page must be an object')
        if any(type(page.get(k)) not in (int, float) or not math.isfinite(page[k]) or page[k] <= 0
               for k in ('width', 'height')):
            raise ValueError('Page dimensions must be positive and finite')
        words = page.get('words')
        if not isinstance(words, list) or len(words) > MAX_WORDS:
            raise ValueError(f'Page exceeds {MAX_WORDS} words')
        if not all(isinstance(w, dict) for w in words):
            raise ValueError('Each word must be an object')
        total_words += len(words)
        if total_words > MAX_DOCUMENT_WORDS:
            raise ValueError('Document exceeds content-pack word budget; split it or use Generic table mode')
        if sum(len(w.get('text', '')) for w in words if isinstance(w.get('text'), str)) > MAX_PAGE_TEXT:
            raise ValueError('Page text exceeds content-pack text budget')
        for word in words:
            if not isinstance(word.get('text'), str) or len(word['text']) > 4096:
                raise ValueError('Word text must be at most 4096 characters')
            if any(type(word.get(k)) not in (int, float) or not math.isfinite(word[k])
                   for k in ('x0', 'x1', 'top', 'bottom')):
                raise ValueError('Invalid word coordinates')
            if word['x1'] < word['x0'] or word['bottom'] < word['top']:
                raise ValueError('Inverted word bounds')


def _deadline(deadline):
    if time.monotonic() > deadline:
        raise ValueError('Content-pack rule budget exceeded; simplify the rules or split the document')


def _page_match(page, pack, deadline=None):
    deadline = time.monotonic() + RULE_BUDGET if deadline is None else deadline
    # Preserve line boundaries in recognition text; never join different pages.
    joined = '\n'.join(text(group) for group in lines(page['words'], pack.extraction['layout']['line_tolerance']))
    anchors = []
    for word in page['words']:
        _deadline(deadline)
        if search(pack.extraction['layout']['anchor_pattern'], word['text'], full=True):
            anchors.append(word)
    rules = pack.recognition
    required = [bool(search(pattern, joined)) for pattern in rules['all']]
    optional = [bool(search(pattern, joined)) for pattern in rules['any']]
    matched = (all(required) and (not optional or any(optional))
               and len(anchors) >= rules['min_anchors'] and bool(anchors))
    evidence = [f"{'Matched' if hit else 'Missing'} required: {pattern}"
                for pattern, hit in zip(rules['all'], required)]
    evidence += [f"{'Matched' if hit else 'Missing'} marker: {pattern}"
                 for pattern, hit in zip(rules['any'], optional)]
    evidence.append(f'{len(anchors)} block anchors')
    score = ((sum(required) + sum(optional) + int(bool(anchors))) /
             (len(required) + len(optional) + 1))
    return matched, score, evidence, anchors


def recognize(pages, packs=None):
    """Evidence scores are rule coverage, not a probability of correct extraction."""
    _check_pages(pages)
    packs = list_packs() if packs is None else packs
    latest = {}
    for pack in packs:
        if pack.manifest['type'] != 'extraction':
            continue
        if pack.id not in latest or tuple(map(int, pack.version.split('.'))) > tuple(map(int, latest[pack.id].version.split('.'))):
            latest[pack.id] = pack
    result = []
    deadline = time.monotonic() + RULE_BUDGET
    for pack in latest.values():
        best = (False, 0., [], [])
        matched_pages = []
        failure = None
        for number, page in enumerate(pages, 1):
            try:
                _deadline(deadline)
                candidate = _page_match(page, pack, deadline)
            except ValueError as error:
                failure = str(error)
                matched_pages = []
                break
            if candidate[0]:
                matched_pages.append(number)
            if (candidate[0], candidate[1]) > (best[0], best[1]):
                best = candidate
        result.append({**pack_metadata(pack), 'matched': bool(matched_pages), 'score': best[1],
                       'pages': matched_pages, 'evidence': best[2] + ([f'Rule error: {failure}'] if failure else []),
                       'error': failure})
    return sorted(result, key=lambda r: (-r['matched'], -r['score'], r['id']))


def _integer(value, grouped=False):
    """An int for plain ASCII digits; with `grouped`, also strict thousands (1,055).

    Anything else (12O, 1,05, 12.5) is not an unambiguous integer: None.
    """
    if value.isascii() and value.isdigit():
        return int(value)
    if grouped and re.fullmatch(r'[0-9]{1,3}(?:,[0-9]{3})+', value):
        return int(value.replace(',', ''))
    return None


def _field(groups, field, page, deadline, grouped=False):
    for group in groups:
        _deadline(deadline)
        match = search(field['pattern'], text(group))
        if not match:
            continue
        start, end = match.span(1)
        if start < 0 or start == end:
            continue
        cursor, selected = 0, []
        for word in group:
            if cursor < end and cursor + len(word['text']) > start:
                selected.append(word)
            cursor += len(word['text']) + 1
        value = match.group(1).strip()
        provenance = source(selected, page)
        if provenance is None:
            continue
        number = _integer(value, grouped) if field['type'] == 'integer' else None
        parsed = value if number is None else number
        provenance.update(rule_id=field['id'], raw_text=value, parsed_value=parsed, normalized_value=parsed)
        if field['type'] == 'integer' and number is None:
            provenance['issues'].append(f"{field['label']} is not an unambiguous integer")
        return value, provenance
    return '', None


def _matching_lines(groups, pattern, deadline, invert=False):
    result = []
    for group in groups:
        _deadline(deadline)
        if bool(search(pattern, text(group))) != invert:
            result.append(group)
    return result


def _printed_grid_content(grid, spec, deadline):
    """Interpret dot-matrix borders without editing the source word objects.

    OCR often reads dotted/colon rules as semicolons. Only suppress long rules,
    or narrow punctuation repeated on at least three lines away from quantity
    axes. A single mark, punctuation attached to a value, or a mark in a data
    column is ambiguous and must remain available for review.
    """
    punctuation = '.:;·'
    cleaned = []
    for group in grid:
        _deadline(deadline)
        kept = []
        for word in group:
            value = word['text'].strip()
            dots = sum(char in punctuation for char in value)
            # A long rule can contain one or two spurious OCR letters, e.g.
            # 'é;..................i.................................'.
            rule = (dots >= 12 and len(value) - dots <= 2
                    and dots / max(1, len(value)) >= .9
                    and word['x1'] - word['x0'] >= 4 * spec['tolerance'])
            if not rule:
                kept.append(word)
        if kept:
            cleaned.append(kept)
    if not cleaned:
        return cleaned

    def position(word):
        return {'left': word['x0'], 'right': word['x1'],
                'center': (word['x0'] + word['x1']) / 2}[spec['alignment']]

    axes = [position(word) for word in cleaned[0]
            if search(spec['column_pattern'], word['text'], full=True)]
    if not axes:
        return cleaned
    clusters = []
    for row, group in enumerate(cleaned):
        _deadline(deadline)
        for word in group:
            _deadline(deadline)
            value = word['text'].strip()
            point = position(word)
            if (not value or any(char not in punctuation for char in value)
                    or word['x1'] - word['x0'] > spec['tolerance']
                    or any(abs(point - axis) <= spec['tolerance'] for axis in axes)):
                continue
            cluster = next((item for item in clusters if abs(point - item[0]) <= 3), None)
            if cluster is None:
                cluster = (point, set(), set())
                clusters.append(cluster)
            cluster[1].add(row)
            cluster[2].add(id(word))
    ignored = set().union(*(words for _, rows, words in clusters if len(rows) >= 3))
    return [kept for group in cleaned if (kept := [word for word in group if id(word) not in ignored])]


def _merge_header(header, gap, deadline):
    """Join heading fragments at most `gap` points apart (copies; words stay intact)."""
    merged = []
    for word in header:
        _deadline(deadline)
        if merged and word['x0'] - merged[-1]['x1'] <= gap:
            previous = merged[-1]
            previous['text'] += ' ' + word['text']
            previous['x1'] = max(previous['x1'], word['x1'])
            previous['top'] = min(previous['top'], word['top'])
            previous['bottom'] = max(previous['bottom'], word['bottom'])
        else:
            merged.append(dict(word))
    return merged


def _geometry_grid_rows(grid, page, record, parent_id, piece_count, config, reconcile, deadline, *, record_totals=None):
    """Opt-in sparse matrix: captured axes, explicit total rows, no OCR repair."""
    spec = config['geometry']
    grid = _printed_grid_content(grid, spec, deadline)
    if not grid:
        return [], [], ['No readable grid content — verify the raw OCR']
    def position(word):
        return {'left': word['x0'], 'right': word['x1'],
                'center': (word['x0'] + word['x1']) / 2}[spec['alignment']]
    def label(pattern, value):
        match = search(pattern, value, full=True)
        return match.group(1) if match else ''
    header = grid[0]
    gap = spec.get('header_merge_gap')
    if gap:
        header = _merge_header(header, gap, deadline)
    axes = [(word, label(spec['column_pattern'], word['text'])) for word in header]
    labels_valid = bool(axes) and all(value for _, value in axes)
    clean = (bool(axes) and len(axes) <= 256
             and len({value for _, value in axes if value}) == sum(bool(value) for _, value in axes))
    def header_position(word):
        return {'left': word['x0'], 'right': word['x1'],
                'center': (word['x0'] + word['x1']) / 2}[spec.get('header_alignment', spec['alignment'])]
    points = [header_position(word) for word, _ in axes]
    clean = clean and all(b - a > 2 * spec['tolerance'] for a, b in zip(points, points[1:]))
    output, provenance, totals, sums = [], [], {}, Counter()
    subtotal_rules = spec.get('subtotal_rows', [])
    subtotals = {rule['field']: {} for rule in subtotal_rules}
    subtotal_invalid = set()
    subtotal_started = False
    issues = [] if clean and labels_valid else ['Grid axes ambiguous — verify raw grid tokens']
    valid = clean and labels_valid
    for r, group in enumerate(grid[1:], 2):
        _deadline(deadline)
        if spec.get('row_label_zone'):
            label_limit = min(axes[0][0]['x0'], points[0] - spec['tolerance']) - spec['tolerance'] if points else 0
            axis_words = [word for word in group if word['x1'] < label_limit]
            cells = [word for word in group if word not in axis_words]
            first = dict(axis_words[0]) if axis_words else None
            if first:
                first.update(text=' '.join(word['text'] for word in axis_words),
                             x0=min(word['x0'] for word in axis_words), x1=max(word['x1'] for word in axis_words),
                             top=min(word['top'] for word in axis_words), bottom=max(word['bottom'] for word in axis_words))
        else:
            first, cells, axis_words = group[0], group[1:], [group[0]]
        subtotal_label = first['text'].strip(' :;·.') if first else ''
        matches = [rule['field'] for rule in subtotal_rules
                   if subtotal_label and search(rule['pattern'], subtotal_label, full=True)]
        subtotal = matches[0] if len(matches) == 1 else None
        if matches:
            subtotal_started = True
        if len(matches) > 1:
            subtotal_invalid.update(matches)
        if len(matches) > 1 or (subtotal_started and not matches):
            if cells:
                issues.append('Unrecognized or ambiguous subtotal-area row — inspect Raw extraction')
            continue
        if not cells:
            continue
        is_total = not subtotal_rules and bool(first and search(spec['total_row_pattern'], first['text'], full=True))
        row_label = '' if subtotal else 'TOTAL' if is_total else label(spec['row_pattern'], first['text']) if first else ''
        used = set()
        row_issues = [] if row_label or subtotal else ['Non-numeric row label']
        if (spec.get('row_label_zone') and row_label and not is_total and first
                and not any(char in first['text'] for char in '\"”″')):
            row_issues.append('Width label punctuation uncertain — verify printed size')
        # A row label must lie strictly to the left of the first quantity axis.
        if clean and first and position(first) >= points[0] - spec['tolerance']:
            row_issues.append('Ambiguous row alignment')
        valid = valid and not row_issues
        row_source = source(axis_words, page, row_issues) if axis_words and not subtotal else None
        if row_source:
            row_source.update(rule_id='grid.geometry.row_label', raw_text=first['text'])
        for word in cells:
            token_issues = list(row_issues)
            column_label, column = '', ''
            candidates = [i for i, point in enumerate(points)
                          if abs(point - position(word)) <= spec['tolerance']] if clean else []
            if subtotal and not candidates:
                if not all(char in '.:;·' for char in word['text'].strip()):
                    issues.append('Unaligned subtotal token — inspect Raw extraction')
                continue  # No printed length to attach this token to.
            if (subtotal and all(char in '.:;·' for char in word['text'].strip())
                    and word['x1'] - word['x0'] <= 3):
                continue  # Printed borders can land inside the alignment tolerance.
            if len(candidates) != 1 or candidates[0] in used:
                token_issues.append('Ambiguous column alignment')
            else:
                index = candidates[0]
                used.add(index)
                column = str(index + 1)
                column_label = axes[index][1]
                if not column_label:
                    token_issues.append('Unreadable column label')
                elif (spec.get('row_label_zone') and not any(char in axes[candidates[0]][0]['text'] for char in '\"\'’′')):
                    token_issues.append('Length label punctuation uncertain — verify printed length')
            numeric = word['text'].isascii() and word['text'].isdigit()
            if not numeric:
                token_issues.append('Non-numeric OCR token')
            if subtotal:
                collected = subtotals[subtotal]
                if column_label and column_label in collected:
                    token_issues.append('Duplicate subtotal')
                if token_issues:
                    subtotal_invalid.add(subtotal)
                else:
                    collected[column_label] = int(word['text'])
            elif token_issues:
                valid = False
            elif is_total:
                if column_label in totals:
                    valid = False
                    token_issues.append('Duplicate total')
                totals[column_label] = int(word['text'])
            else:
                sums[column_label] += int(word['text'])
            output.append(dict(record_id=record, tally_id=parent_id, page=str(page),
                               grid_row='total' if is_total or subtotal else str(r - 1), grid_column=column,
                               row_label=row_label, column_label=column_label,
                               row_label_raw=first['text'] if first and not subtotal else '',
                               column_label_raw=axes[int(column) - 1][0]['text'] if column else '',
                               value='' if subtotal else word['text'], review=' • '.join(token_issues)))
            if subtotal:
                output[-1][subtotal] = word['text']
            origin = source([word], page, token_issues)
            origin.update(rule_id=f'grid.geometry.{subtotal}' if subtotal else 'grid.geometry', raw_text=word['text'],
                          parsed_value=int(word['text']) if numeric else None,
                          normalized_value=word['text'] if not token_issues else None)
            if spec.get('row_label_zone') or subtotal:
                column_source = source([axes[int(column) - 1][0]], page) if column else None
                if column_source:
                    column_source.update(rule_id='grid.geometry.column_label', raw_text=axes[int(column) - 1][0]['text'])
                origin['_axis_sources'] = {'row_label': row_source, 'row_label_raw': row_source,
                                           'column_label': column_source, 'column_label_raw': column_source}
            if subtotal:
                origin['_axis_sources'].update({key: None for key in (*subtotals, 'value')})
                origin['_axis_sources'][subtotal] = {key: value for key, value in origin.items()
                                                     if not key.startswith('_')}
            elif subtotals:
                origin.setdefault('_axis_sources', {}).update({key: None for key in subtotals})
            provenance.append(origin)
    if subtotal_rules:
        printed = record_totals or {}
        expected_axes = {name for _, name in axes if name}
        for rule in subtotal_rules:
            key, field = rule['field'], rule['total_field']
            values = subtotals[key]
            complete = clean and labels_valid and key not in subtotal_invalid and values.keys() == expected_axes
            if not complete:
                issues.append(f'{key.replace("_", " ").capitalize()} missing or unreadable — verify printed subtotals')
            if field == config['count_field']:
                totals = values
                valid = valid and complete
            if (complete and (field != config['count_field'] or not valid)
                    and (total := str(printed.get(field, ''))).isascii() and total.isdigit()):
                if sum(values.values()) != int(total):
                    issues.append(f'{key.replace("_", " ").capitalize()} sum {sum(values.values())} differs from printed total {total}')
    if any(row['review'] for row in output):
        issues.append('Detail grid contains uncertain tokens')
    if reconcile:
        if valid and set(totals) == {value for _, value in axes} and piece_count.isascii() and piece_count.isdigit():
            if any(sums[key] != value for key, value in totals.items()):
                issues.append('Grid column totals differ from data cells')
            if sum(totals.values()) != int(piece_count):
                issues.append(f'Grid total {sum(totals.values())} differs from piece count {piece_count}')
        else:
            issues.append('Piece count reconciliation unavailable — verify detail grid')
    return output, provenance, issues


def _strip_marks(group):
    """A line without its leading stray marks (words with no letter or digit)."""
    index = 0
    while index < len(group) and not any(char.isalnum() for char in group[index]['text']):
        index += 1
    return group[index:]


def _total_column_grid(grid, page, record, parent_id, config, reconcile, deadline, *,
                       record_totals=None, printed=None, labels=None):
    """A quantity grid with printed per-row totals (capability grid-total-columns).

    The heading is the first line that starts with `axis_marker` (the title over
    the row labels, e.g. Length). Its words matching a `total_columns` rule (e.g.
    Pieces, Footage) head per-row totals right of the quantity columns; the last
    row without a row label holds the printed totals, which go to `printed`
    (total_field -> word) for grid-scope fields. Rows are checked against their
    count total and each total column against its printed total. Nothing is
    repaired, inferred or moved: a token that fits no column stays flagged.
    `labels` (field id -> label) names the totals in messages.
    """
    spec, rules, tolerance = config['geometry'], config['geometry']['total_columns'], config['geometry']['tolerance']
    printed = {} if printed is None else printed
    start = next((i for i, group in enumerate(grid) if (line := _strip_marks(group))
                  and search(config['axis_marker'], line[0]['text'], full=True)), None)
    if start is None:
        return [], [], ['Grid heading not found — verify the raw OCR']
    grid = _printed_grid_content(grid[start:], spec, deadline)
    if not grid:
        return [], [], ['No readable grid content — verify the raw OCR']

    def position(word, key='alignment'):
        return {'left': word['x0'], 'right': word['x1'],
                'center': (word['x0'] + word['x1']) / 2}[spec.get(key, spec['alignment'])]

    def label(pattern, value):
        match = search(pattern, value, full=True)
        return match.group(1) if match else ''

    def spaced(points):
        return all(b - a > 2 * tolerance for a, b in zip(points, points[1:]))

    header = _strip_marks(grid[0])
    if spec.get('header_merge_gap'):
        header = _merge_header(header, spec['header_merge_gap'], deadline)
    title = []
    while header and search(config['axis_marker'], header[0]['text'], full=True):
        title.append(header[0]['text'])  # the heading over the row labels, not a column
        header = header[1:]
    columns, heads, heads_clean = [], {}, True
    for word in header:
        _deadline(deadline)
        matched = [rule for rule in rules if search(rule['pattern'], word['text'], full=True)]
        if not matched:
            columns.append((word, label(spec['column_pattern'], word['text'])))
        elif len(matched) > 1 or matched[0]['field'] in heads:
            heads_clean = False
        else:
            heads[matched[0]['field']] = word
    points = [position(word, 'header_alignment') for word, _ in columns]
    totals = sorted(((position(heads[rule['field']], 'header_alignment'), rule) for rule in rules
                     if rule['field'] in heads), key=lambda item: item[0])
    aligned = bool(columns) and len(columns) <= 256 and spaced(points)
    heads_clean = (heads_clean and aligned and len(totals) == len(rules)
                   and totals[0][0] > points[-1] + 2 * tolerance and spaced([p for p, _ in totals]))
    column_labels = [value for _, value in columns]
    issues = []
    if not heads_clean:
        issues.append('Grid axes ambiguous — verify raw grid tokens')
    elif not all(column_labels) or len(set(column_labels)) != len(column_labels):
        issues.append('Column heading unreadable — verify the column labels in the detail grid')
    zones = totals if heads_clean else []
    bounds = [(a + b) / 2 for (a, _), (b, _) in zip(zones, zones[1:])]
    # Ink right of the last heading (scanner edges, margin marks) is outside the
    # table: it stays in Raw extraction but is not read as a grid token.
    right_limit = max((position(word, 'header_alignment') for word in header), default=math.inf) + tolerance
    label_limit = min(columns[0][0]['x0'], points[0] - tolerance) - tolerance if columns else -math.inf
    names = {rule['field']: (labels or {}).get(rule['total_field'])
             or (heads[rule['field']]['text'] if rule['field'] in heads else rule['field'].replace('_', ' '))
             for rule in rules}
    count_rule = next((rule for rule in rules if rule['total_field'] == config['count_field']), None)

    def place(word):
        """('total', rule) for a per-row total, else ('cell', column index or None)."""
        point = position(word)
        if zones and point > points[-1] + tolerance:
            return 'total', zones[bisect_right(bounds, point)][1]
        candidates = [i for i, axis in enumerate(points) if abs(axis - point) <= tolerance] if aligned else []
        return 'cell', candidates[0] if len(candidates) == 1 else None

    rows = []
    for group in grid[1:]:
        _deadline(deadline)
        label_words = [word for word in group if word['x1'] < label_limit]
        cells = [word for word in group if word['x1'] >= label_limit and position(word) <= right_limit]
        # A row without any digit is a printed rule or a stray mark, not grid data.
        if any(char in '0123456789' for word in (*label_words, *cells) for char in word['text']):
            rows.append((label_words, [(word, *place(word)) for word in cells]))
    totals_row = None
    if rows:
        label_words, cells = rows[-1]
        if ((not label_words and any(kind == 'total' for _, kind, _ in cells)) or
                (label_words and search(spec['total_row_pattern'], text(label_words), full=True))):
            totals_row, rows = rows[-1], rows[:-1]

    output, provenance = [], []

    def emit(word, kind, target, value, grid_row, row_label, label_words, row_issues, token_issues):
        row_source = source(label_words, page, row_issues) if label_words else None
        if row_source:
            row_source.update(rule_id='grid.geometry.row_label', raw_text=text(label_words))
        column = str(target + 1) if kind == 'cell' and target is not None else ''
        heading = columns[target][0] if column else None
        item = dict(record_id=record, tally_id=parent_id, page=str(page), grid_row=grid_row,
                    grid_column=column, row_label=row_label, column_label=columns[target][1] if column else '',
                    row_label_raw=text(label_words), column_label_raw=heading['text'] if heading else '',
                    value=word['text'] if kind == 'cell' else '', review=' • '.join(token_issues))
        origin = source([word], page, token_issues)
        origin.update(rule_id=f"grid.total_columns.{target['field']}" if kind == 'total' else 'grid.geometry',
                      raw_text=word['text'], parsed_value=value,
                      normalized_value=word['text'] if not token_issues else None)
        column_source = source([heading], page) if heading else None
        if column_source:
            column_source.update(rule_id='grid.geometry.column_label', raw_text=heading['text'])
        axes = {'row_label': row_source, 'row_label_raw': row_source, 'column_label': column_source,
                'column_label_raw': column_source, **{rule['field']: None for rule in rules}}
        if kind == 'total':
            item[target['field']] = word['text']
            axes.update({'value': None, target['field']: {k: v for k, v in origin.items() if not k.startswith('_')}})
        origin['_axis_sources'] = axes
        output.append(item)
        provenance.append(origin)

    per_rule = {rule['field']: [] for rule in rules}
    sums, counted, cells_clean = Counter(), 0, True
    for number, (label_words, cells) in enumerate(rows, 1):
        _deadline(deadline)
        row_label = label(spec['row_pattern'], text(label_words)) if label_words else ''
        row_issues = [] if row_label else ['Non-numeric row label'] if label_words else ['Row label missing']
        entries, counts, seen, used, clean = [], [], {rule['field']: [] for rule in rules}, set(), True
        for word, kind, target in cells:
            token_issues = []
            if kind == 'total':
                value = _integer(word['text'], grouped=True)
                seen[target['field']].append(value)
            else:
                value = _integer(word['text'])
                if target is None or target in used:
                    token_issues.append('Ambiguous column alignment')
                    clean = False
                else:
                    used.add(target)
                    if not columns[target][1]:
                        token_issues.append('Unreadable column label')
                if value is None:
                    clean = False
                else:
                    counts.append(value)
                    if target is not None:
                        sums[target] += value
            if value is None:
                token_issues.append('Non-numeric OCR token')
            entries.append((word, kind, target, value, token_issues))
        problems = []
        for key, values in seen.items():
            per_rule[key].append(values[0] if len(values) == 1 else None)
            if len(values) > 1:
                problems.append(f'More than one {names[key]} value in a row')
        name = f"{' '.join(title) or 'Row'} {row_label or '?'}"
        printed_count = seen[count_rule['field']] if count_rule else []
        if (reconcile and clean and len(printed_count) == 1 and printed_count[0] is not None
                and sum(counts) != printed_count[0]):
            problems.append(f'{name}: counts sum to {sum(counts)}, printed {names[count_rule["field"]]} '
                            f'{printed_count[0]}')
        issues.extend(problems)
        cells_clean = cells_clean and clean
        counted += sum(counts)
        for word, kind, target, value, token_issues in entries:
            emit(word, kind, target, value, str(number), row_label, label_words, row_issues,
                 [*row_issues, *token_issues, *problems])

    found, column_totals, columns_clean = {rule['field']: [] for rule in rules}, {}, True
    if totals_row is None:
        issues.append('Printed totals row not found — verify the raw OCR')
    else:
        label_words, cells = totals_row
        for word, kind, target in cells:
            token_issues = []
            if kind == 'total':
                value = _integer(word['text'], grouped=True)
                found[target['field']].append((word, value))
            else:
                value = _integer(word['text'])
                if target is None or target in column_totals:
                    token_issues.append('Ambiguous column alignment')
                    columns_clean = False
                else:
                    column_totals[target] = value
                columns_clean = columns_clean and value is not None
            if value is None:
                token_issues.append('Non-numeric OCR token')
            emit(word, kind, target, value, 'total', 'TOTAL', label_words, [], token_issues)
    for rule in rules:
        words = found[rule['field']]
        if len(words) == 1:
            printed[rule['total_field']] = words[0][0]
        elif words:
            issues.append(f"More than one printed {names[rule['field']]} total — verify raw grid tokens")
    if reconcile:
        count_words = found[count_rule['field']] if count_rule else []
        count_total = count_words[0][1] if len(count_words) == 1 else None
        by_cells = count_total is not None and bool(rows) and cells_clean
        if by_cells and counted != count_total:
            issues.append(f"Grid total {counted} differs from printed {names[count_rule['field']]} {count_total}")
        for rule in rules:
            key = rule['field']
            total = found[key][0][1] if len(found[key]) == 1 else None
            values = per_rule[key]
            # Rounded row values (e.g. footage) may miss an exactly computed total by
            # up to half a unit per row, plus half for the total's own rounding.
            allowed = (len(values) + 1) // 2 if rule.get('rounded') else 0
            if rule is count_rule and by_cells and counted == count_total:
                pass  # the counts prove the total; the row checks above cover each row's value
            elif totals_row is None:
                pass  # already reported: the printed totals row is missing
            elif total is not None and values and all(value is not None for value in values):
                if abs(sum(values) - total) > allowed:
                    issues.append(f'{names[key]} rows sum to {sum(values)}; printed total {total}')
            else:
                issues.append(f'{names[key]} total check unavailable — verify detail grid')
            # A total the pack also reads elsewhere (a block field) must agree with the grid.
            stated = _integer(str((record_totals or {}).get(rule['total_field'], '')), grouped=True)
            if total is not None and stated is not None and stated != total:
                issues.append(f'Printed {names[key]} total {total} differs from {rule["total_field"]} {stated}')
        # Column totals are optional (many tallies print none); when printed, each
        # must match its column of counts.
        if column_totals or not columns_clean:
            if not columns_clean or not cells_clean:
                issues.append('Column totals check unavailable — verify detail grid')
            elif any(sums[i] != value for i, value in column_totals.items()) or \
                    any(value and i not in column_totals for i, value in sums.items()):
                issues.append('Grid column totals differ from data cells')
    if any(item['review'] for item in output):
        issues.append('Detail grid contains uncertain tokens')
    return output, provenance, issues


def _grid_rows(grid, page, record, parent_id, piece_count, config, reconcile, deadline, *, record_totals=None,
               printed_totals=None, labels=None):
    """Return raw tokens, geometric labels and reconciliation issues, not guesses."""
    if 'total_columns' in config.get('geometry', {}):
        return _total_column_grid(grid, page, record, parent_id, config, reconcile, deadline,
                                  record_totals=record_totals, printed=printed_totals, labels=labels)
    if 'geometry' in config:
        return _geometry_grid_rows(grid, page, record, parent_id, piece_count, config, reconcile, deadline,
                                   record_totals=record_totals)
    output, provenance = [], []
    header = grid[0]
    total_index = None
    for i, word in enumerate(header):
        _deadline(deadline)
        if search(config['total_pattern'], word['text'], full=True):
            total_index = i
            break
    axes = header[1:total_index] if total_index is not None else header[1:]
    clean = (len(header) <= 256 and bool(search(config['axis_marker'], header[0]['text'], full=True)) and bool(axes)
             and all(w['text'].isascii() and w['text'].isdigit() for w in axes)
             and len({w['text'] for w in axes}) == len(axes))
    totals, valid_totals = [], clean and total_index is not None
    issues = [] if clean else ['Grid axes ambiguous — verify raw grid tokens']
    for r, group in enumerate(grid):
        _deadline(deadline)
        row_label = group[0]['text'] if r else ''
        if r and not row_label.isdigit():
            valid_totals = False
        used = set()
        for c, word in enumerate(group):
            _deadline(deadline)
            column_label, token_issues = '', []
            if r and c == 0 and not row_label.isdigit():
                token_issues.append('Non-numeric row label')
            if not clean:
                token_issues.append('Unverified grid axes')
            elif r and c:
                nearest = min(range(1, len(header)), key=lambda j: abs(header[j]['x0'] - word['x0']))
                distance = abs(header[nearest]['x0'] - word['x0'])
                spacing = median([b['x0'] - a['x0'] for a, b in zip(header, header[1:])])
                if nearest in used or distance > max(4, spacing * .45):
                    token_issues.append('Ambiguous column alignment')
                    valid_totals = False
                else:
                    used.add(nearest)
                    column_label = header[nearest]['text']
                    if nearest == total_index:
                        if word['text'].isascii() and word['text'].isdigit():
                            totals.append(int(word['text']))
                        else:
                            valid_totals = False
                if not word['text'].isascii() or not word['text'].isdigit():
                    token_issues.append('Non-numeric OCR token')
            output.append(dict(record_id=record, tally_id=parent_id, page=str(page), grid_row=str(r + 1),
                               grid_column=str(c + 1), row_label=row_label, column_label=column_label,
                               value=word['text'], review=' • '.join(token_issues)))
            item_source = source([word], page, token_issues)
            item_source.update(rule_id='grid', raw_text=word['text'], parsed_value=word['text'], normalized_value=word['text'])
            provenance.append(item_source)
        if r and total_index not in used:
            valid_totals = False
    if reconcile:
        if valid_totals and totals and piece_count.isascii() and piece_count.isdigit():
            if sum(totals) != int(piece_count):
                issues.append(f'Grid total {sum(totals)} differs from piece count {piece_count}')
        else:
            issues.append('Piece count reconciliation unavailable — verify detail grid')
    if any(row['review'] for row in output) and clean:
        issues.append('Detail grid contains uncertain tokens')
    return output, provenance, issues


def _summary_page(groups, anchors, number, metadata, pack, offset, deadline):
    config = pack.extraction['summary_rows']
    fields = pack.extraction['fields']
    first = min(anchors, key=lambda w: (w['top'], w['x0']))
    top = (first['top'] + first['bottom']) / 2
    body, candidates, totals = [], [], []
    rule = pack.validation.get('row_totals')
    for group in groups:
        _deadline(deadline)
        y = median((w['top'] + w['bottom']) / 2 for w in group)
        if y <= top or first in group:
            continue
        line = text(group)
        is_total = rule and search(rule['pattern'], line)
        if is_total:
            totals.append(group)
        if is_total or search(config['end_pattern'], line):
            break
        body.extend(group)
        if search(config['row_pattern'], line):
            candidates.append(y)
    # Each word belongs to at most one row, even when wrapped cells approach
    # the next row. Ties go to the earlier baseline.
    candidates.sort()
    row_words = [[] for _ in candidates]
    for word in body:
        _deadline(deadline)
        y = (word['top'] + word['bottom']) / 2
        index = bisect_left(candidates, y)
        choices = range(max(0, index - 1), min(len(candidates), index + 1))
        best = min(choices, default=None, key=lambda i: abs(candidates[i] - y))
        if best is not None and abs(candidates[best] - y) <= config['row_radius']:
            row_words[best].append(word)

    def cell(group, key):
        left, right = config['columns'][key]
        words = [w for w in group if left <= (w['x0'] + w['x1']) / 2 - first['x0'] < right]
        return [w for line in lines(words, pack.extraction['layout']['line_tolerance']) for w in line]

    extracted = []
    for group in row_words:
        _deadline(deadline)
        if not group:
            continue
        # A cell may wrap; preserve reading order inside its geometry.
        origins = {'page': source(group, number), 'record_id': source(group, number)}
        values = {'page': str(number), 'record_id': str(offset + len(extracted) + 1)}
        issues = []
        for field in fields:
            key = field['id']
            selected = cell(group, key) if field['scope'] == 'block' else []
            value, provenance = (_field([selected], field, number, deadline) if field['scope'] == 'block'
                                 else metadata[key])
            values[key] = value
            if not value and field['required']:
                issue = f"{field['label']} missing or unreadable"
                provenance = source(selected or group, number, [issue])
                provenance.update(rule_id=key, raw_text=text(selected), parsed_value=None, normalized_value=None)
            if provenance:
                origins[key] = deepcopy(provenance)
                issues.extend(provenance['issues'])
        for check in pack.validation['ambiguous']:
            key = check['field']
            if values.get(key) and search(check['pattern'], values[key]):
                issues.append(check['message'])
                origins[key]['issues'].append(check['message'])
        extracted.append((values, origins, group, issues))

    if rule and extracted:
        by_id = {f['id']: f for f in fields}
        for key in rule['fields']:
            label = by_id[key]['label']
            # Totals and rows use the same column and parse rule, not adjacent prices.
            printed = _field([cell(totals[0], key)], by_id[key], number, deadline)[1] if totals else None
            observed = [origins.get(key, {}).get('parsed_value') for _, origins, _, _ in extracted]
            expected = printed['parsed_value'] if printed else None
            if type(expected) is not int or any(type(v) is not int for v in observed):
                issue = f'{label} total check unavailable'
            elif sum(observed) != expected:
                issue = f'{label} total mismatch: rows sum to {sum(observed)}, printed total is {expected}'
            else:
                continue
            for _, origins, _, issues in extracted:
                issues.append(issue)
                if key in origins:
                    origins[key]['issues'].append(issue)
    for values, origins, group, issues in extracted:
        values['review'] = ' • '.join(issues)
        origins['review'] = source(group, number, issues)
    return [(values, origins) for values, origins, _, _ in extracted]


PACK_OPTIONS_ENV = 'SUMMIT_PACK_OPTIONS'


def pack_option(pack, name, chosen=None):
    """A pack option's value: the caller's choice if valid, else the pack default.

    Without an explicit choice, the GUI's selection arrives as JSON in the
    worker's environment, so every extraction path honours it.
    """
    spec = (pack.extraction or {}).get('options', {}).get(name)
    if spec is None:
        return None
    if chosen is None:
        try:
            chosen = json.loads(os.environ.get(PACK_OPTIONS_ENV, '{}'))
        except ValueError:
            chosen = {}
    value = chosen.get(name) if isinstance(chosen, dict) else None
    return value if value in {c['value'] for c in spec['choices']} else spec['default']


_TALLY_FIELDS = (('sort_code', 'Sort code'), ('species', 'Species'), ('thickness', 'Thickness'),
                 ('grade', 'Grade'), ('inspector', 'Inspector'), ('pieces', 'Pieces'),
                 ('board_feet', 'Total BF'))


def _tally_block(table):
    """Rows for one bundle: its details, then its grid as printed."""
    label = table['label_source']
    details = {**table['fields'], 'pieces': table['pieces'], 'board_feet': table['board_feet']}
    width = max(2, len(table['grid']['header']))

    def pad(values, origins):
        return values + [''] * (width - len(values)), origins + [None] * (width - len(origins))

    note = '; '.join(table['issues']) or ('Rows match the printed pieces and BF' if table['reconciled'] else '')
    block = [pad(['Bundle ID', table['bundle_id'] or '(unread)', 'Page', str(table['page'])],
                 [None, label, None, None])]
    for key, title in _TALLY_FIELDS:
        value = details.get(key)
        block.append(pad([title, '' if value is None else str(value)],
                         [None, dict(label, issues=[]) if label else None]))
    if note:
        block.append(pad(['Review', note], [None, dict(label, issues=table['issues']) if label else None]))
    block.append(pad([], []))
    block.append(pad(list(table['grid']['header']), [table['grid']['header_source']] * len(table['grid']['header'])))
    for row in table['grid']['rows']:
        block.append(pad(list(row['values']), [dict(s, issues=row['issues']) if isinstance(s, dict) else s
                                               for s in row['sources']]))
    return block


# Set on every bundle parse_pages makes: its tally sheets' sources start at the first
# body row. Older bundles listed the header row's sources first, so every tally cell
# showed (and was flagged from) the PDF spot of the cell above it; gui realigns them.
TALLY_SOURCES_ALIGNED = 'tally_sources_aligned'


def tally_body_sources(origins):
    """A tally sheet's sources, one row per body row, as every sheet keeps them.

    ``origins`` has a row for every sheet row. The first, a block's Bundle ID line,
    is the sheet's header and has no PDF source (``sources[sheet][r]`` belongs to
    table row r, sheet row r + 1). That label's own issues (say, OCR engines
    disagreeing on the line) move to the first detail row, read from the same line.
    """
    if not origins:
        return []
    header, *body = origins
    label = header[1] if isinstance(header, list) and len(header) > 1 else None
    issues = label.get('issues') if isinstance(label, dict) else None
    first = body[0] if body and isinstance(body[0], list) else []
    if issues and len(first) > 1 and isinstance(first[1], dict):
        known = list(first[1].get('issues') or [])
        first = list(first)
        first[1] = dict(first[1], issues=known + [issue for issue in issues if issue not in known])
        body[0] = first
    return body


def tally_sheets(tables, name, layout, taken):
    """Yield (sheet name, rows, sources): one per bundle, or one combined sheet.

    rows[0], the first bundle's Bundle ID line, is the sheet's header, so sources
    has one row per body row (rows[1:]) like every other sheet's.
    """
    if not tables:
        return
    if layout == 'single':
        blocks = [_tally_block(t) for t in tables]
        width = max(len(r[0]) for b in blocks for r in b)
        rows, origins = [], []
        for n, block in enumerate(blocks):
            if n:
                rows.append([''] * width)
                origins.append([None] * width)
            for values, row_origins in block:
                rows.append(values + [''] * (width - len(values)))
                origins.append(row_origins + [None] * (width - len(row_origins)))
        yield name, rows, tally_body_sources(origins)
        return
    used = set(taken)
    for n, table in enumerate(tables, 1):
        base = f"Tally {table['bundle_id'] or f'unread {n}'}"[:31]
        sheet, k = base, 2
        while sheet.casefold() in {u.casefold() for u in used}:
            sheet = f'{base[:27]} ({k})'
            k += 1
        used.add(sheet)
        block = _tally_block(table)
        yield sheet, [v for v, _ in block], tally_body_sources([o for _, o in block])


def parse_pages(pages, pack, options=None):
    """Run a validated extraction Pack over word boxes; return None if unsupported.

    `options` holds values for the pack's declared options (e.g. tally_layout).
    """
    if pack.manifest['type'] != 'extraction':
        raise ValueError('An extraction pack is required')
    _check_pages(pages)
    deadline = time.monotonic() + RULE_BUDGET
    config = pack.extraction
    layout, fields = config['layout'], config['fields']
    grid_fields = {field['id']: field for field in fields if field['scope'] == 'grid'}
    grid_config = config.get('grid')
    records, record_sources, details, detail_sources, raw, raw_sources, warnings = [], [], [], [], [], [], []
    inherited = {}
    for number, page in enumerate(pages, 1):
        _deadline(deadline)
        words = page['words']
        groups = lines(words, layout['line_tolerance'])
        for group in groups:
            provenance = source(group, number)
            raw.append([str(number), *[str(round(v, 3)) for v in provenance['bbox']], text(group)])
            raw_sources.append([provenance] * len(RAW_HEADERS))
        matched, _, _, anchors = _page_match(page, pack, deadline)
        if not matched:
            warnings.append(f'Page {number}: no supported layout recognized; retained in Raw extraction.')
            continue
        first_top = min(w['top'] for w in anchors)
        header = lines([w for w in words if w['top'] < first_top - layout['padding']], layout['line_tolerance'])
        metadata = {}
        for field in (f for f in fields if f['scope'] == 'document'):
            value, provenance = _field(header, field, number, deadline)
            if value and field['inherit']:
                inherited[field['id']] = (value, provenance)
            metadata[field['id']] = (value, provenance) if value or not field['inherit'] else inherited.get(field['id'], ('', None))
        if grid_config is None:
            result = _summary_page(groups, anchors, number, metadata, pack, len(records), deadline)
            if not result:
                warnings.append(f'Page {number}: no readable summary rows; retained in Raw extraction.')
            for values, origins in result:
                records.append(values)
                record_sources.append(origins)
            continue
        columns = []
        for anchor in sorted(anchors, key=lambda w: w['x0']):
            if not columns or abs(anchor['x0'] - median(w['x0'] for w in columns[-1])) > page['width'] * layout['column_gap_ratio']:
                columns.append([anchor])
            else:
                columns[-1].append(anchor)
        starts = [median(w['x0'] for w in column) for column in columns]
        for col, column in enumerate(columns):
            left = 0 if col == 0 else starts[col] - layout['padding']
            right = starts[col + 1] - layout['padding'] if col + 1 < len(columns) else page['width']
            ordered = sorted(column, key=lambda w: w['top'])
            for index, anchor in enumerate(ordered):
                _deadline(deadline)
                top = anchor['top'] - layout['padding']
                bottom = ordered[index + 1]['top'] - layout['padding'] if index + 1 < len(ordered) else page['height']
                block = [w for w in words if left <= (w['x0'] + w['x1']) / 2 < right and top <= w['top'] < bottom]
                block_lines = lines(block, layout['line_tolerance'])
                record_id = f'p{number}-c{col + 1}-b{index + 1}'
                values = {'record_id': record_id, 'page': str(number)}
                sources = {key: source([anchor], number) for key in values}
                for key, (value, provenance) in metadata.items():
                    values[key], sources[key] = value, deepcopy(provenance)
                issues = []
                for field in fields:
                    key = field['id']
                    if field['scope'] == 'grid':
                        values[key], sources[key] = '', None  # a printed grid total, read below
                        continue
                    if field['scope'] == 'block':
                        values[key], sources[key] = _field(block_lines, field, number, deadline)
                    if not values.get(key) and field['required']:
                        issue = f"{field['label']} missing or unreadable"
                        issues.append(issue)
                        sources[key] = source(block, number, [issue])
                        sources[key].update(rule_id=key, raw_text='', parsed_value=None, normalized_value=None)
                    elif sources.get(key):
                        issues.extend(sources[key]['issues'])
                for rule in pack.validation['ambiguous']:
                    if (rule['field'] not in grid_fields and values.get(rule['field'])
                            and search(rule['pattern'], values[rule['field']])):
                        issues.append(rule['message'])
                        sources[rule['field']]['issues'].append(rule['message'])
                markers = _matching_lines(block_lines, grid_config['after_pattern'], deadline)
                grid_top = max(w['bottom'] for w in markers[-1]) if markers else bottom
                grid = lines([w for w in block if w['top'] > grid_top + 1], layout['line_tolerance'])
                end_pattern = grid_config.get('geometry', {}).get('end_pattern')
                if end_pattern:
                    for index, group in enumerate(grid):
                        _deadline(deadline)
                        if search(end_pattern, text(group)):
                            grid = grid[:index]
                            break
                grid = _matching_lines(grid, grid_config['exclude_pattern'], deadline, invert=True)
                tokens, origins, printed = None, None, {}
                if not grid:
                    issues.append('Detail grid missing')
                else:
                    tokens, origins, grid_issues = _grid_rows(grid, number, record_id,
                        values[grid_config['id_field']], values[grid_config['count_field']], grid_config,
                        pack.validation['reconcile_count'], deadline, record_totals=values, printed_totals=printed,
                        labels={field['id']: field['label'] for field in fields})
                    issues.extend(grid_issues)
                for field in grid_fields.values():
                    # Grid fields are the printed totals the grid found; their pattern reads that token.
                    key, word = field['id'], printed.get(field['id'])
                    if word is not None:
                        values[key], sources[key] = _field([[word]], field, number, deadline, grouped=True)
                    if not values[key] and field['required']:
                        issue = f"{field['label']} missing or unreadable"
                        issues.append(issue)
                        sources[key] = source([word] if word else block, number, [issue])
                        sources[key].update(rule_id=key, raw_text=word['text'] if word else '',
                                            parsed_value=None, normalized_value=None)
                    elif sources.get(key):
                        issues.extend(sources[key]['issues'])
                    for rule in pack.validation['ambiguous']:
                        if rule['field'] == key and values[key] and search(rule['pattern'], values[key]):
                            issues.append(rule['message'])
                            sources[key]['issues'].append(rule['message'])
                if tokens is not None:
                    if 'detail-context' in pack.manifest.get('requires', []):
                        for token, origin in zip(tokens, origins):
                            for field in fields:
                                token.setdefault(field['id'], values.get(field['id'], ''))
                            origin['_context_sources'] = sources
                    details.extend(tokens)
                    detail_sources.extend(origins)
                    if len(details) > MAX_DETAIL_ROWS:
                        raise ValueError('Content pack produced too many detail rows')
                values['review'] = ' • '.join(issues)
                sources['review'] = source(block, number, issues)
                records.append(values)
                record_sources.append(sources)
    if not records:
        return None
    for rule in pack.validation['unique_fields']:
        key = rule['field']
        counts = Counter(row.get(key) for row in records if row.get(key))
        for row, provenance in zip(records, record_sources):
            if row.get(key) and counts[row[key]] > 1:
                row['review'] = ' • '.join(filter(None, [row['review'], rule['message']]))
                provenance[key]['issues'].append(rule['message'])
                provenance['review']['issues'].append(rule['message'])
    sheets, sources, schemas, sheet_roles = {}, {}, {}, {}
    for schema, rows, origins in ((pack.records, records, record_sources), (pack.details, details, detail_sources)):
        if schema is None:
            continue
        name = schema['name']
        columns = schema['columns']
        sheets[name] = [[c['label'] for c in columns], *[[row.get(c['id'], '') for c in columns] for row in rows]]
        sources[name] = []
        for origin in origins:
            if isinstance(origin, dict) and ('_axis_sources' in origin or '_context_sources' in origin):
                axes, context = origin.get('_axis_sources', {}), origin.get('_context_sources', {})
                cell = {key: value for key, value in origin.items() if not key.startswith('_')}
                projected = []
                for column in columns:
                    key = column['id']
                    if key in axes:
                        projected.append(axes[key])
                    elif key in context and key not in ('record_id', 'page', 'review'):
                        projected.append(context[key])
                    else:
                        projected.append(cell)
                sources[name].append(projected)
            else:
                sources[name].append([origin.get(c['id']) if isinstance(origin, dict) and 'bbox' not in origin else origin
                                      for c in columns])
        schemas[name] = deepcopy(columns)
        sheet_roles[name] = schema.get('role', 'main' if schema is pack.records else 'extra')
    tally = config.get('tally_sheet')
    if tally is not None and records:
        # Imported lazily: the tally reader builds on this module's helpers.
        from supplemental_tallies import tally_tables
        known = {row.get('bundle_id') for row in records if row.get('bundle_id')}
        tables, used = tally_tables(pages, tally, deadline, known)
        layout = pack_option(pack, 'tally_layout', options)
        for name, rows, origins in tally_sheets(tables, tally['name'], layout, set(sheets)):
            sheets[name] = rows
            sources[name] = origins
            schemas[name] = [dict(id=f'c{i}', label=str(label), type='text')
                             for i, label in enumerate(rows[0])]
            sheet_roles[name] = 'extra'
        if tables:
            # Those pages were read after all, just not as bundle rows.
            warnings = [w for w in warnings if not any(
                w.startswith(f'Page {page}: no supported layout') for page in used)]
    sheets[RAW_SHEET] = [RAW_HEADERS, *raw]
    sources[RAW_SHEET] = raw_sources
    sheet_roles[RAW_SHEET] = 'extra'
    review = sum(bool(row['review']) for row in records)
    metadata = pack_metadata(pack)
    return {'version': 1, 'kind': 'content_pack', 'pack': metadata, 'primary_sheet': pack.records['name'],
            'summary': (f"Found {len(records)} {'summary rows' if grid_config is None else 'blocks'}; "
                        f'{review} need review. {pack.name} {pack.version}.'),
            'sheets': sheets, 'sources': sources, 'schemas': schemas,
            'sheet_roles': sheet_roles,
            'original_raw': deepcopy({'rows': [RAW_HEADERS, *raw], 'sources': raw_sources}),
            'warnings': warnings, TALLY_SOURCES_ALIGNED: True}


def _bundle_columns(bundle, sheet=None, columns=None, header_row=None):
    """Where an any-pack packing-list profile reads each bundle field.

    Returns (sheet, {field: column}, chosen, header_row): by field ID from a primary
    sheet that provides the bundle fields, otherwise from `sheet` (a generic table's
    ``Data`` sheet by default) using `columns` or, failing that, the exact headings of
    its first row that names every required field. `header_row` is the table row
    holding those headings (0, the table's own header, unless titles come first).
    `chosen` is true when columns were matched by heading or given explicitly.
    """
    from packinglist import (BUNDLE_FIELD_LABELS, BUNDLE_SOURCE_FIELDS, REQUIRED_BUNDLE_FIELDS,
                             find_heading_row, match_bundle_columns, reads_bundle_rows)
    sheets = bundle.get('sheets') or {}
    primary = bundle.get('primary_sheet')
    if sheet is None and columns is None and header_row is None and primary in sheets:
        ids = [column.get('id') for column in (bundle.get('schemas') or {}).get(primary) or []]
        if reads_bundle_rows(ids) and len(set(ids)) == len(ids):
            return (primary, {field: ids.index(field) for field in BUNDLE_SOURCE_FIELDS if field in ids},
                    False, 0)
    if sheet is None:
        sheet = 'Data' if 'Data' in sheets else primary if primary in sheets else next(iter(sheets), None)
    if sheet not in sheets or not sheets[sheet]:
        raise ValueError('there is no table to read bundle rows from')
    table = sheets[sheet]
    if header_row is None:
        header_row = (find_heading_row(table) if columns is None else None) or 0
    if type(header_row) is not int or not 0 <= header_row < len(table):
        raise ValueError('the heading row is not a row of the table')
    headings = [str(value) for value in table[header_row]]
    duplicates = {}
    if columns is None:
        columns, duplicates = match_bundle_columns(headings)
    else:
        columns = dict(columns)
        if (any(field not in BUNDLE_SOURCE_FIELDS for field in columns)
                or any(type(column) is not int or not 0 <= column < len(headings) for column in columns.values())
                or len(set(columns.values())) != len(columns)):
            raise ValueError('each packing-list field needs its own column of the table')
    missing = [field for field in REQUIRED_BUNDLE_FIELDS if field not in columns]
    if missing:
        reasons = [f'{BUNDLE_FIELD_LABELS[field]} is named by more than one column ('
                   + ', '.join(headings[column] for column in duplicates[field]) + ')'
                   for field in missing if field in duplicates]
        unnamed = [BUNDLE_FIELD_LABELS[field] for field in missing if field not in duplicates]
        if unnamed:
            reasons.insert(0, f'no column of {sheet!r} is headed ' + ', '.join(unnamed))
        raise ValueError('; '.join(reasons))
    return sheet, columns, True, header_row


# A word that marks a printed summary row (Total, Totals, Subtotal, Sub-total, Grand total).
_TOTAL_WORD = re.compile(r'(?i)\b(?:sub\s*-?\s*)?totals?\b')


def _cell(row, column):
    value = row[column] if column is not None and column < len(row) else ''
    return '' if value is None else str(value).strip()


def _not_a_bundle(row, headings, positions, kind):
    """True for a row of a chosen table that lists no bundle: a blank row, a repeated
    heading row, a row typed as a heading/total, or a printed Total/Subtotal row.

    Only the cells mapped to bundle fields count, and a row that names a bundle ID is
    kept, so a note such as "Total BFT missing" elsewhere never drops a bundle.
    """
    from packinglist import heading_key
    cells = [_cell(row, column) for column in positions.values()]
    if kind not in ('data', None, '') or not any(cells):
        return True
    if all(heading_key(_cell(row, column)) == heading_key(_cell(headings, column))
           for column in positions.values()):
        return True
    identifier = _cell(row, positions.get('bundle_id'))
    return ((not identifier or bool(_TOTAL_WORD.search(identifier)))
            and any(_TOTAL_WORD.search(cell) for cell in cells))


def apply_profile(bundle, profile, *, sheet=None, columns=None, header_row=None):
    """Add a company-specific output sheet; never mutate extracted/raw values.

    A profile reads the primary sheet of its base pack by field ID. A bundle
    packing-list profile whose base pack is ``*`` reads any extraction instead: by
    field ID when the primary sheet provides the bundle fields, otherwise from the
    columns of `sheet` that `columns` ({field: column index}) or, failing that, the
    exact column headings name. Those headings are the table's header unless
    `header_row` (or, without `columns`, the first row naming every required field)
    says otherwise; rows above them are not read. Rows read by heading leave out
    blank, repeated-heading and Total/Subtotal rows: they are not bundles, and the
    report sums its own.
    """
    from packinglist import ANY_PACK, BUNDLE_FIELD_LABELS, BUNDLE_PROFILE_FIELDS
    config = profile.profile if profile.manifest['type'] == 'profile' else {}
    any_pack = config.get('base_pack') == ANY_PACK
    if not config or (not any_pack and config['base_pack'] != (bundle.get('pack') or {}).get('id')):
        raise ValueError('Company profile does not target the selected extraction pack')
    name = config['name']
    if len(name) > 31 or any(c in name for c in '[]:*?/\\') or name.startswith("'") or name.endswith("'"):
        raise ValueError('Invalid company-profile sheet name')
    if name.casefold() in {s.casefold() for s in bundle['sheets']}:
        raise ValueError('Company-profile sheet name conflicts with an extraction sheet')
    columns_config = config['columns']
    chosen, header = False, 0
    if any_pack:
        source_sheet, positions, chosen, header = _bundle_columns(bundle, sheet, columns, header_row)
    else:
        source_sheet = bundle['primary_sheet']
        ids = [c['id'] for c in bundle['schemas'][source_sheet]]
        positions = {field: ids.index(field) for field in ids}
    if 'pdf_layout' in config:
        from packinglist import OPTIONAL_DETAIL_LABELS
        projected = {column['field'] for column in columns_config}
        columns_config = [*columns_config, *({'field': field, 'label': label}
                                             for field, label in OPTIONAL_DETAIL_LABELS.items()
                                             if field in positions and field not in projected)]
    if not any_pack and any(c['field'] not in positions for c in columns_config):
        raise ValueError('Company profile references an unknown extracted field')
    table = bundle['sheets'][source_sheet]
    headings = table[header]
    table_sources = (bundle.get('sources') or {}).get(source_sheet) or []
    kinds = (bundle.get('sheet_row_styles') or {}).get(source_sheet) or []
    rows, origins, kept, skipped = [], [], [], 0
    # `index` counts data rows, like sources, row types and marks: table row index + 1.
    for index in range(header, len(table) - 1):
        row = table[index + 1]
        if chosen and _not_a_bundle(row, headings, positions, kinds[index] if index < len(kinds) else None):
            skipped += 1
            continue
        kept.append(index)
        output, sources = [], []
        for column in columns_config:
            position = positions.get(column['field'])
            value = row[position] if position is not None and position < len(row) else ''
            value = '' if value is None else value
            normalized = column.get('mapping', {}).get(value, value)
            output.append(normalized)
            provenance = None
            if position is not None and index < len(table_sources) and position < len(table_sources[index]):
                provenance = deepcopy(table_sources[index][position])
            if provenance:
                provenance.update(normalized_value=normalized, profile_rule=column['field'])
            sources.append(provenance)
        rows.append(output)
        origins.append(sources)
    if any_pack and not rows:
        raise ValueError(f'{source_sheet!r} has no bundle rows')
    headers = [c['label'] for c in columns_config]
    schema = [{'id': c['field'], 'label': c['label'], 'type': 'text'} for c in columns_config]
    if 'pdf_layout' in config:
        # Fail before anything is added: a caller may keep the extraction without the profile.
        from packinglist import packing_list_loads
        packing_list_loads({'profile': {'sheet': name}, 'schemas': {name: schema},
                            'sheets': {name: [headers, *rows]}})
    bundle['sheets'][name] = [headers, *rows]
    bundle['sources'] = dict(bundle.get('sources') or {})
    bundle['schemas'] = dict(bundle.get('schemas') or {})
    bundle['sources'][name] = origins
    bundle['schemas'][name] = schema
    # A value the user still has ticked for checking stays ticked in the profile's copy
    # (and on the report made from it); one they cleared stays clear.
    source_marks = (bundle.get('sheet_rechecks') or {}).get(source_sheet)
    if isinstance(source_marks, list) and source_marks:
        def marked(index, position):
            line = source_marks[index] if index < len(source_marks) else None
            return bool(position is not None and isinstance(line, list) and position < len(line) and line[position])
        bundle['sheet_rechecks'] = dict(bundle['sheet_rechecks'])
        bundle['sheet_rechecks'][name] = [[marked(index, positions.get(c['field'])) for c in columns_config]
                                          for index in kept]
    if 'pdf_layout' in config:
        raw_name = 'Bundle Data'
        suffix = 2
        existing_names = {sheet.casefold() for sheet in bundle['sheets'] if sheet != name}
        while raw_name.casefold() in existing_names:
            raw_name = f'Bundle Data {suffix}'
            suffix += 1
        bundle['sheets'][raw_name] = bundle['sheets'].pop(name)
        bundle['sources'][raw_name] = bundle['sources'].pop(name)
        bundle['schemas'][raw_name] = bundle['schemas'].pop(name)
        if name in (bundle.get('sheet_rechecks') or {}):
            bundle['sheet_rechecks'][raw_name] = bundle['sheet_rechecks'].pop(name)
    existing = list(bundle['sheets'])
    primary = bundle.get('primary_sheet')
    declared_roles = bundle.get('sheet_roles', {})
    roles = {sheet: declared_roles.get(sheet, 'main' if sheet == primary else 'extra')
             for sheet in existing}
    roles[name] = config.get('sheet_role', 'main')
    if 'pdf_layout' in config:
        roles[raw_name] = 'extra'
    bundle['sheet_roles'] = roles
    bundle['sheet_styles'] = dict(bundle.get('sheet_styles', {}))
    bundle['sheet_styles'][name] = config.get('style', {})
    bundle['profile'] = pack_metadata(profile)
    absent = [BUNDLE_FIELD_LABELS[field] for field in BUNDLE_PROFILE_FIELDS
              if any_pack and field not in positions]
    if chosen or absent:
        # Say which column became which field, so the reading can be checked at a glance.
        def heading(column):
            text = _cell(headings, column)
            return text or f'column {column + 1}'
        used = ', '.join(f'{heading(column)} → {BUNDLE_FIELD_LABELS[field]}'
                         for field, column in sorted(positions.items(), key=lambda item: item[1])
                         if field in BUNDLE_FIELD_LABELS)
        note = f'{name} reads {source_sheet!r}: {used}.'
        if header:
            note += (f" Its headings are table row {header}; the {header} row"
                     f"{'s' if header != 1 else ''} above them are not read.")
        if absent:
            note += f" Not in that table, so left blank: {', '.join(absent)}."
        if skipped:
            note += f" Left out {skipped} blank, heading or total row{'s' if skipped != 1 else ''}."
        bundle['warnings'] = [*bundle.get('warnings', []), note]
        bundle['profile']['source'] = {
            'sheet': source_sheet, 'note': note, 'header_row': header,
            'columns': {field: heading(column) for field, column in positions.items()}}
    if 'pdf_layout' in config:
        bundle['profile'].update(pdf_layout=config['pdf_layout'], sheet=name, raw_sheet=raw_name)
        from packinglist import make_edit_report_table
        make_edit_report_table(bundle, raw_name, name, config.get('style', {}),
                               config.get('group_heading', 'title'))
        tally_name = _profile_tally_sheet(bundle, config, name)
        if tally_name:
            roles[tally_name] = 'main'
            bundle['profile']['tally_sheet'] = tally_name
    # Order what the bundle holds now: the profile may have added a tallies sheet and
    # moved a base pack's own sheet aside, so the snapshot taken above is not enough.
    tally_name = (bundle.get('profile') or {}).get('tally_sheet')
    current = list(bundle['sheets'])

    def place(sheet):
        position = existing.index(sheet) if sheet in existing else len(existing) + current.index(sheet)
        return (sheet == RAW_SHEET, roles.get(sheet, 'extra') != 'main',
                sheet not in (name, tally_name), sheet != name, position)

    ordered = sorted(current, key=place)
    for added in (name, tally_name):
        if added and added not in ordered:
            ordered.append(added)
    bundle['sheet_roles'] = roles
    bundle['sheets'] = {sheet: bundle['sheets'][sheet] for sheet in ordered if sheet in bundle['sheets']}
    bundle['sources'] = {sheet: bundle['sources'][sheet] for sheet in ordered if sheet in bundle['sources']}
    bundle['schemas'] = {sheet: bundle['schemas'][sheet] for sheet in ordered if sheet in bundle['schemas']}
    return bundle


def _profile_tally_sheet(bundle, config, report_name):
    """Lay the base pack's bundle tallies out as the profile's own main sheet.

    The profile takes the name it wants, moving a base pack's sheet of that name aside
    as the projected rows move to Bundle Data. Returns the sheet's name, or None when
    the extraction reads no length × width detail: then there is no tallies sheet.
    """
    wanted = config.get('tally_sheet')
    if not wanted:
        return None
    from packinglist import TALLY_DATA_SHEET, TALLY_SHEET, make_tally_table
    name = (wanted.get('name') if isinstance(wanted, dict) else None) or TALLY_SHEET
    roles = bundle.get('sheet_roles') or {}
    sources = [sheet for sheet in bundle['sheets']
               if sheet not in (report_name, bundle['profile'].get('raw_sheet'))
               and _reads_tallies(bundle, sheet)]
    if not sources:
        return None
    if name in bundle['sheets']:           # the base pack already prints a sheet of this name
        moved, suffix = TALLY_DATA_SHEET, 2
        while moved in bundle['sheets']:
            moved = f'{TALLY_DATA_SHEET} {suffix}'
            suffix += 1
        for key in ('sheets', 'sources', 'schemas', 'sheet_rechecks', 'sheet_references',
                    'sheet_row_styles', 'sheet_styles', 'sheet_subtotals'):
            holder = bundle.get(key)
            if isinstance(holder, dict) and name in holder:
                bundle[key] = dict(holder)
                bundle[key][moved] = bundle[key].pop(name)
        roles[moved] = 'extra'
        bundle['sheet_roles'] = roles
        bundle['profile']['moved_tally_sheet'] = [name, moved]
        sources = [moved if sheet == name else sheet for sheet in sources]
    # Both sheets read in the same order: the bundles as the packing list lists them.
    listed = _listed_bundles(bundle, report_name) or _listed_bundles(bundle, bundle['profile'].get('raw_sheet'))
    return make_tally_table(bundle, sources, name, config.get('style', {}), listed)


def _listed_bundles(bundle, sheet):
    """The bundle IDs a sheet lists, in its own order (its data rows only)."""
    if not sheet:
        return []
    ids = [column['id'] for column in (bundle.get('schemas') or {}).get(sheet) or []]
    if 'bundle_id' not in ids:
        return []
    column = ids.index('bundle_id')
    rows = (bundle.get('sheets') or {}).get(sheet) or []
    kinds = (bundle.get('sheet_row_styles') or {}).get(sheet) or []
    listed = []
    for index, row in enumerate(rows[1:]):
        kind = kinds[index] if index < len(kinds) else 'data'
        if kind == 'data' and column < len(row) and str(row[column]).strip():
            listed.append(str(row[column]).strip())
    return listed


def _reads_tallies(bundle, sheet):
    """True for a sheet written as a bundle tally: its first column labels a Bundle ID."""
    rows = (bundle.get('sheets') or {}).get(sheet) or []
    from packinglist import _tally_key
    for row in rows[:40]:
        if row and _tally_key(row[0]) == 'bundle id' and any(str(cell or '').strip() for cell in row[1:]):
            return True
    return False


def _resolve(reference, packs, kind):
    candidates = [p for p in packs if p.manifest['type'] == kind and reference in (p.id, f'{p.id}@{p.version}')]
    if not candidates:
        raise ValueError(f'Selected {kind} pack is missing or disabled: {reference}')
    return max(candidates, key=lambda p: tuple(map(int, p.version.split('.'))))


def _rule_text(pattern):
    """A recognition rule as the words it looks for, when it is that simple.

    (?i)\\bTotal\\s+Pieces\\b reads as “Total Pieces”; a rule with real regex
    syntax left in it is shown as written.
    """
    text = re.sub(r'^\(\?[a-zA-Z]+\)', '', pattern)
    text = re.sub(r'^\^|(?<!\\)\$$|\\b', '', text)
    text = re.sub(r'\\s[+*]?|\[ \\t\][+*]?', ' ', text)
    if re.search(r'(?<!\\)[\[\](){}|?*+.^$]|\\[A-Za-z0-9]', text):
        return pattern
    text = ' '.join(re.sub(r'\\(.)', r'\1', text).split())
    text = re.sub(r' (?=[:;,.])', '', text)
    return f'“{text}”' if text else pattern


def _unmatched_rules(entry):
    """The recognition rules that failed on a pack's closest page."""
    return [_rule_text(line.split(': ', 1)[1]) for line in (entry or {}).get('evidence', ())
            if line.startswith('Missing')]


def _no_match_reason(chosen, recognition):
    """Say which rules failed and why that usually happens.

    "Unsupported layout" alone is a dead end: the evidence naming the exact
    unmatched rule has already been computed. The usual causes are a document
    from another supplier (often one another pack recognizes), the page the pack
    needs being absent, and an unreliable scanned text layer.
    """
    message = f'{chosen.name} does not recognize a supported layout in this document'
    entry = next((r for r in recognition if r['id'] == chosen.id), None)
    missing = _unmatched_rules(entry)
    others = [r['name'] for r in recognition if r.get('matched') and r['id'] != chosen.id]
    if not missing and not others:
        return message
    message += '.'
    if missing:
        message += f" Not found on its closest page: {'; '.join(missing)}."
    if others:
        return (message + f" This document matches {' and '.join(others)} instead: choose "
                f"{'that pack' if len(others) == 1 else 'one of those packs'}, or Auto.")
    return (message + f' If this is not a {chosen.name} document, choose its own pack, or Auto '
            'for generic extraction. If it is, check that the page this pack reads is still in '
            'the document (removing it in Organize PDF removes what the pack matches on); on a '
            'scan, the text layer is the likely cause: re-run OCR (table-aware OCR compares '
            'scan resolutions) and check Extraction details.')


def profile_reads_pack(profile, pack):
    """True if this company profile can read the rows of this extraction pack."""
    from packinglist import ANY_PACK, reads_bundle_rows
    if profile.profile['base_pack'] == ANY_PACK:
        ids = [column['id'] for column in pack.records['columns']]
        return reads_bundle_rows(ids)
    return profile.profile['base_pack'] == pack.id


def reads_any_pack(profile):
    """True for a packing-list profile that reads any extraction, not one supplier's."""
    from packinglist import ANY_PACK
    return profile.manifest['type'] == 'profile' and profile.profile.get('base_pack') == ANY_PACK


def remove_profile(bundle):
    """Remove the sheets a packing-list profile added, leaving the extraction as read."""
    profile = bundle.pop('profile', None) or {}
    names = {profile.get('sheet'), profile.get('raw_sheet'), profile.get('tally_sheet')} - {None}
    for key, value in list(bundle.items()):
        if isinstance(value, dict) and (key in ('sheets', 'sources', 'schemas') or key.startswith('sheet_')):
            bundle[key] = {sheet: entry for sheet, entry in value.items() if sheet not in names}
    moved = profile.get('moved_tally_sheet')
    if moved and moved[1] in bundle.get('sheets', {}):
        # The base pack's own tally sheet gets its name back.
        taken, given = moved
        for key, value in list(bundle.items()):
            if isinstance(value, dict) and given in value and (
                    key in ('sheets', 'sources', 'schemas') or key.startswith('sheet_')):
                bundle[key] = {taken if sheet == given else sheet: entry for sheet, entry in value.items()}
    note = (profile.get('source') or {}).get('note')
    if note:
        bundle['warnings'] = [warning for warning in bundle.get('warnings', []) if warning != note]
    return bundle


def apply_table_profile(bundle, profile_id, packs=None):
    """Make an any-pack packing-list profile's sheet from a generic table, or say why not.

    Generic extraction still succeeds when the table's headings do not name the
    bundle fields: a warning names what was missing, so the columns can be chosen.
    """
    try:
        profile = _resolve(profile_id, list_packs() if packs is None else packs, 'profile')
    except ValueError as error:
        bundle.setdefault('warnings', []).append(f'Company profile not applied: {error}')
        return bundle
    if not reads_any_pack(profile):
        return bundle
    try:
        apply_profile(bundle, profile)
    except ValueError as error:
        bundle.setdefault('warnings', []).append(
            f'{profile.name} not made: {error}. Choose its columns with Content packs → '
            'Make Summit packing list…')
    return bundle


def extract_pages(pages, pack_id='auto', profile_id=None, packs=None):
    """Recognize and read pages with a content pack, then apply a company profile.

    Returns (None, metadata) for generic extraction. A supplier profile requires
    its own pack. An any-pack packing-list profile never blocks extraction: Auto
    prefers the one matching pack it can read, generic tables get the profile
    later (`apply_table_profile`), and an unreadable result keeps a warning.
    """
    packs = list_packs() if packs is None else packs
    metadata = {'recognition': [], 'warnings': []}
    profile = None
    if profile_id:
        try:
            profile = _resolve(profile_id, packs, 'profile')
        except ValueError:
            if pack_id != 'generic':
                raise
    any_pack = profile is not None and reads_any_pack(profile)
    # A supplier profile reads only its own pack, so it cannot fall back to generic.
    strict = bool(profile_id) and not any_pack
    if pack_id == 'generic':
        if strict:
            raise ValueError('A company profile requires an extraction pack, not Generic table mode')
        return None, metadata
    automatic = pack_id == 'auto'
    try:
        metadata['recognition'] = recognize(pages, packs)
    except ValueError as error:
        if not automatic or strict:
            raise
        metadata['warnings'].append(f'Content-pack recognition skipped: {error}; using generic extraction.')
        return None, metadata
    metadata['warnings'].extend(f"{r['name']}: {r['error']}" for r in metadata['recognition'] if r.get('error'))
    if automatic:
        if any(r.get('error') for r in metadata['recognition']):
            if strict:
                raise ValueError('Recognition is incomplete; select an extraction pack explicitly before applying a company profile')
            metadata['warnings'].append('Content-pack recognition incomplete; using generic extraction.')
            return None, metadata
        matches = [r for r in metadata['recognition'] if r['matched']]
        if len(matches) > 1 and profile is not None:
            # The chosen profile says which kind of rows are wanted, e.g. a packet
            # with an invoice and a packing list: only the packing-list pack has bundles.
            readable = [r for r in matches if profile_reads_pack(
                profile, _resolve(f"{r['id']}@{r['version']}", packs, 'extraction'))]
            if len(readable) == 1:
                metadata['warnings'].append(
                    f"Several content packs match; using {readable[0]['name']}, the one "
                    f'{profile.name} reads. Select a pack explicitly to use another.')
                matches = readable
        if len(matches) != 1:
            if len(matches) > 1:
                metadata['warnings'].append('Multiple content packs match; using generic extraction. Select a pack explicitly to resolve.')
            elif metadata['recognition']:
                # Falling back silently leaves the user to guess why their pack
                # did not apply; name the closest one and what it was missing.
                closest = metadata['recognition'][0]
                missing = _unmatched_rules(closest)
                metadata['warnings'].append(
                    f"No content pack recognized this document; using generic extraction. "
                    f"Closest was {closest['name']} "
                    f"({closest['score'] * 100:.0f}% of its rules)"
                    + (f", unmatched: {'; '.join(missing)}" if missing else '') + '.')
            if strict:
                raise ValueError('No unambiguous extraction pack selected for the company profile')
            return None, metadata
        pack_id = f"{matches[0]['id']}@{matches[0]['version']}"
    chosen = _resolve(pack_id, packs, 'extraction')
    try:
        bundle = parse_pages(pages, chosen)
    except ValueError as error:
        if not automatic or strict:
            raise
        metadata['warnings'].append(f'{chosen.name} could not extract safely: {error}; using generic extraction.')
        return None, metadata
    if bundle is None:
        raise ValueError(_no_match_reason(chosen, metadata['recognition']))
    bundle['recognition'] = metadata['recognition']
    bundle['warnings'].extend(metadata['warnings'])
    if any_pack:
        try:
            apply_profile(bundle, profile)
        except ValueError as error:
            bundle['warnings'].append(f'{profile.name} not made: {error}.')
    elif profile is not None:
        apply_profile(bundle, profile)
    return bundle, metadata


def _needs_pack(profile_id, packs):
    """True if the profile reads only one supplier's pack (so generic cannot stand in)."""
    if not profile_id:
        return False
    try:
        return not reads_any_pack(_resolve(profile_id, packs, 'profile'))
    except ValueError:
        return True


def extract_document(path, pack_id='auto', profile_id=None):
    if pack_id == 'generic':
        try:
            packs = list_packs() if profile_id else []
        except (ValueError, OSError):
            packs = []
        return extract_pages([], pack_id, profile_id, packs=packs)
    packs = list_packs()
    strict = _needs_pack(profile_id, packs)
    if not packs:
        if pack_id != 'auto' or strict:
            raise ValueError('Selected pack unavailable; install or enable it in Content Packs')
        return None, {'recognition': [], 'warnings': ['No content packs are installed or enabled; using generic extraction.']}
    try:
        import pdfplumber
    except ImportError:
        if pack_id != 'auto' or strict:
            raise ValueError('Content packs require pdfplumber; install the application plumber extra')
        return None, {'recognition': [], 'warnings': ['pdfplumber unavailable; content-pack extraction skipped.']}
    with pdfplumber.open(path) as document:
        if len(document.pages) > MAX_PAGES:
            issue = 'Document exceeds content-pack page limit; use Generic table mode or split the PDF'
            if pack_id == 'auto' and not strict:
                return None, {'recognition': [], 'warnings': [issue + '; using generic extraction.']}
            raise ValueError(issue)
        pages = [{'width': p.width, 'height': p.height,
                  'words': p.extract_words(x_tolerance=2, y_tolerance=3)} for p in document.pages]
    return extract_pages(pages, pack_id, profile_id, packs)


def test_pack(path):
    """Execute synthetic fixture/expected pairs without importing any pack code."""
    pack = load_pack(path)
    fixtures = sorted((pack.root / 'tests').glob('*pages.json'))
    if not fixtures:
        raise ValueError('Pack has no *pages.json regression fixtures')
    results = []
    for fixture in fixtures:
        suffix = fixture.name.removesuffix('pages.json').rstrip('-')
        expected_name = 'expected.json' if suffix == 'synthetic' else f'expected-{suffix}.json'
        expected_path = fixture.with_name(expected_name)
        if not expected_path.exists():
            raise ValueError(f'Missing expected fixture: {expected_path.name}')
        pages = json.loads(fixture.read_text(encoding='utf-8'))
        expected = json.loads(expected_path.read_text(encoding='utf-8'))
        bundle = parse_pages(pages, pack)
        rows = []
        if bundle:
            keys = [c['id'] for c in pack.records['columns']]
            rows = [dict(zip(keys, row)) for row in bundle['sheets'][pack.records['name']][1:]]
        if len(rows) != expected['record_count']:
            raise ValueError(f'{fixture.name}: expected {expected["record_count"]} records, got {len(rows)}')
        key = pack.extraction.get('grid', {}).get('id_field', 'record_id')
        for wanted in expected.get('records', []):
            candidates = [r for r in rows if r[key] == wanted[key]]
            if len(candidates) != 1 or any(candidates[0].get(k) != v for k, v in wanted.items()):
                raise ValueError(f'{fixture.name}: record mismatch: {wanted}')
        for issue in expected.get('review_contains', []):
            if not any(issue in r['review'] for r in rows):
                raise ValueError(f'{fixture.name}: missing review reason: {issue}')
        for issue in expected.get('warning_contains', []):
            if not bundle or not any(issue in w for w in bundle['warnings']):
                raise ValueError(f'{fixture.name}: missing warning: {issue}')
        results.append(f'{fixture.name}: {len(rows)} records, OK')
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    test = sub.add_parser('test', help='Run synthetic page-box fixtures in a pack')
    test.add_argument('pack')
    args = parser.parse_args(argv)
    try:
        for result in test_pack(args.pack):
            print(result)
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(1, f'Pack test failed: {error}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
