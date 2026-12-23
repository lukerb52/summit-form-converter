"""Guided OCR primitives. Geometry uses displayed (rotated) PDF points."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import math
from contextlib import contextmanager
import tempfile
from pathlib import Path


@contextmanager
def masked_pdf(path, regions, dpi=350):
    """Ephemeral visual masks: excluded pixels and hidden text never reach engines.

    Render only affected pages, retaining displayed page coordinates. Never modify
    the original, and never trust an underlying text layer beneath a white box.
    """
    import fitz
    from PIL import Image, ImageDraw
    from tableocr import Options
    Options(dpi=dpi)
    with tempfile.TemporaryDirectory(prefix='summit-ignore-') as tmp:
        with fitz.open(path) as original, fitz.open() as result:
            options = Options(dpi=dpi)
            if len(original) > options.max_pages:
                raise RuntimeError('Ignore masking page limit exceeded')
            rendered_pixels = 0
            if any(r.get('kind') != 'ignore' or type(r.get('page')) is not int or
                   not 0 <= r['page'] < len(original) for r in regions):
                raise ValueError('Invalid ignore region page or kind')
            for number, page in enumerate(original):
                masks = [r for r in regions if r['page'] == number]
                if not masks:
                    result.insert_pdf(original, from_page=number, to_page=number)
                    continue
                for region in masks:
                    validate_region(region, page.rect.width, page.rect.height)
                scale = dpi / 72
                pixels = page.rect.width * page.rect.height * scale * scale
                rendered_pixels += pixels
                if pixels > options.max_pixels or rendered_pixels > options.max_document_pixels:
                    raise RuntimeError('Ignore page exceeds rendering pixel limit')
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB)
                image = Image.frombytes('RGB', (pix.width, pix.height), pix.samples)
                draw = ImageDraw.Draw(image)
                for region in masks:
                    x0, y0, x1, y1 = region['bbox']
                    draw.rectangle((math.floor(x0 * scale), math.floor(y0 * scale),
                                    math.ceil(x1 * scale), math.ceil(y1 * scale)), fill='white')
                import io
                stream = io.BytesIO()
                image.save(stream, format='PNG')
                target = result.new_page(width=page.rect.width, height=page.rect.height)
                target.insert_image(target.rect, stream=stream.getvalue())
            target_path = str(Path(tmp) / 'masked.pdf')
            result.save(target_path)
        yield target_path


def identity(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def reread_cells(path, sources, cancel=None, recognize=None, *, florence_model_dir=None):
    """Re-OCR each cell's source box; returns {(row, col): text}.

    Tesseract by default; with `florence_model_dir`, the local Florence-2 model
    reads the box instead (slow on a CPU: several seconds per cell).
    `sources` maps (row, column) to a provenance dict with a 1-based `page` and
    a `bbox` in PDF points. The box is padded slightly, since OCR boxes hug the
    ink. Cells without usable provenance are skipped, never guessed.
    """
    import fitz
    if florence_model_dir and recognize is None:
        from florenceocr import FlorenceRecognizer
        recognize = FlorenceRecognizer(florence_model_dir)
        options = dict(call_timeout=120, timeout=120 * max(1, len(sources)))
    else:
        options = {}
    readings = {}
    with fitz.open(path) as doc:
        sizes = [(page.rect.width, page.rect.height) for page in doc]
    for cell, source in sources.items():
        try:
            page = int(source['page']) - 1
            x0, y0, x1, y1 = (float(v) for v in source['bbox'])
            width, height = sizes[page]
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        if page < 0:
            continue
        pad = 2.0
        box = [max(0.0, x0 - pad), max(0.0, y0 - pad), min(width, x1 + pad), min(height, y1 + pad)]
        if not (box[0] < box[2] and box[1] < box[3]):
            continue
        result = retry(path, dict(page=page, kind='text', bbox=box), cancel, recognize, **options)
        readings[cell] = ' '.join(' '.join(row) for row in result['rows']).strip()
    return readings


def validate_region(region, width, height):
    if region.get('kind') not in ('text', 'table', 'ignore', 'header', 'totals'):
        raise ValueError('Choose text, table or ignore')
    box = region.get('bbox', [])
    if len(box) != 4 or any(type(v) not in (int, float) or not math.isfinite(v) for v in box):
        raise ValueError('Invalid region coordinates')
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        raise ValueError('Region must be inside one page')
    if type(region.get('page')) is not int or region['page'] < 0:
        raise ValueError('Invalid page')
    for key, lo, hi in (('rows', y0, y1), ('columns', x0, x1)):
        values = region.get(key, [])
        if not isinstance(values, list) or len(values) > 30:
            raise ValueError('At most 30 separators per axis')
        if any(type(v) not in (int, float) or not math.isfinite(v) or not lo < v < hi for v in values):
            raise ValueError('Separators must be PDF points strictly inside the region')
        if values != sorted(set(values)):
            raise ValueError('Separators must be unique and increasing')
    if (len(region.get('rows', [])) + 1) * (len(region.get('columns', [])) + 1) > 100:
        raise ValueError('At most 100 guided cells')
    return region


def merge_cells(current, baseline, proposed, target, protected=()):
    """Atomic positional patch; never append, duplicate rows, or overwrite conflicts."""
    r0, c0 = target
    if r0 < 1 or c0 < 0 or not proposed:
        raise ValueError('Select a data cell, not a header')
    result = deepcopy(current)
    for dr, row in enumerate(proposed):
        for dc, value in enumerate(row):
            r, c = r0 + dr, c0 + dc
            if r >= len(current) or r >= len(baseline) or c >= len(current[r]) or c >= len(baseline[r]):
                raise ValueError('Retry does not fit existing cells; insert rows/columns first')
            if current[r][c] != baseline[r][c] or (r, c) in protected:
                raise ValueError(f'Manual edit conflict at row {r}, column {c + 1}; nothing changed')
            result[r][c] = str(value)
    return result


# Grid-wide flags share one cause per tally (its axes could not be read reliably), so they are
# merged into a single decision instead of one item per grid token.
GRID_CAUSES = ('unverified grid axes', 'grid axes ambiguous', 'detail grid contains uncertain tokens')
# Consequences of an unreadable grid, folded into that tally's grid check when one exists.
GRID_CONSEQUENCES = ('piece count reconciliation unavailable', 'non-numeric row label', 'non-numeric ocr token',
                     'ambiguous column alignment', 'unreadable column label')
RECORD_FIELDS = (('tally_id', 'Tally ID', 'Tally'), ('bundle_id', 'Bundle ID', 'Bundle'))


def _record_of(bundle, sheet, row):
    """('Tally', '00827656') for the record a sheet row belongs to, if the extraction says."""
    rows = bundle.get('sheets', {}).get(sheet, [])
    if not (isinstance(row, int) and 0 < row < len(rows)):
        return None
    ids = [column.get('id') for column in bundle.get('schemas', {}).get(sheet) or []]
    header = rows[0]
    for field, label, noun in RECORD_FIELDS:
        index = ids.index(field) if field in ids else header.index(label) if label in header else -1
        if 0 <= index < len(rows[row]) and str(rows[row][index]).strip():
            # A pack may keep the detail parent field tally_id but head it "Bundle ID":
            # name the record the way the sheet does, so both sheets agree.
            if index < len(header) and str(header[index]).strip().casefold() == 'bundle id':
                noun = 'Bundle'
            return noun, str(rows[row][index]).strip()
    return None


def _union(boxes):
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _merge_grid_findings(items):
    merged, positions = {}, {}
    for position, item in enumerate(items):
        lower = item.get('message', '').lower()
        if item.get('record') and item.get('page') and any(cause in lower for cause in GRID_CAUSES):
            key = (item['page'], item['record'])
            merged.setdefault(key, []).append(item)
            positions.setdefault(key, position)
    if not merged:
        return items
    folded = {}
    for item in items:
        lower = item.get('message', '').lower()
        key = (item.get('page'), item.get('record'))
        if key in merged and any(c in lower for c in GRID_CONSEQUENCES):
            folded.setdefault(key, []).append(item)
    replacement = {}
    for key, members in merged.items():
        page, record = key
        cells = [m for m in members if 'unverified grid axes' in m['message'].lower()] or members
        anchor = cells[0]
        label = members[0]['record_label']
        extra = folded.get(key, [])
        notes = sorted({m['message'].split(' — ')[0] for m in extra})
        replacement[positions[key]] = dict(
            id=f'grid:{page}:{record}', kind='ambiguous', record=record, record_label=label,
            message=f'Grid layout unverified — {label}' + (f' ({len(cells)} grid values flagged)' if len(cells) > 1 else ''),
            sheet=anchor['sheet'], row=anchor['row'], column=anchor['column'], page=page,
            bbox=_union(m.get('bbox') for m in cells if m.get('page') == page) or anchor.get('bbox'),
            member_ids=[m['id'] for m in members + extra], grid=True, includes=notes,
            action='Compare the whole grid with the PDF; re-read it as a table if it differs')
        members.extend(extra)
    dropped = {id(m) for members in merged.values() for m in members}
    result = []
    for position, item in enumerate(items):
        if position in replacement:
            result.append(replacement[position])
        elif id(item) not in dropped:
            result.append(item)
    return result


def _merge_missing_fields(items):
    """The same flag on the same value for several tallies on a page (e.g. a blank PO, or one grade
    read ambiguously) is one thing to check, not one per tally."""
    merged, positions = {}, {}
    for position, item in enumerate(items):
        if item.get('record') and item.get('page') and not item.get('grid'):
            key = (item['sheet'], item['column'], item['page'], item['message'], item.get('value', ''))
            merged.setdefault(key, []).append(item)
            positions.setdefault(key, position)
    merged = {key: members for key, members in merged.items() if len(members) > 1}
    if not merged:
        return items
    replacement = {}
    for key, members in merged.items():
        sheet, column, page, message, value = key
        anchor = members[0]
        noun = anchor['record_label'].split()[0].lower()
        nouns = {'tally': 'tallies'}.get(noun, noun + 's')
        shown = f' “{value}”' if value else ''
        replacement[positions[key]] = dict(
            anchor, id=f'same:{sheet}:{column}:{page}:{message}:{value}',
            message=f'{message}{shown} — {len(members)} {nouns} on page {page}',
            record_label=f'{len(members)} {nouns}', member_ids=[m['id'] for m in members],
            rows=[m['row'] for m in members])
    dropped = {id(m) for members in merged.values() for m in members}
    result = []
    for position, item in enumerate(items):
        if position in replacement:
            result.append(replacement[position])
        elif id(item) not in dropped:
            result.append(item)
    return result


LOW_CONFIDENCE = 70  # an OCR reading below this is listed for a double-check


def scan_flags(source):
    """Why the scan wants this cell double-checked: its review notes, plus a note
    when its OCR confidence is low (the Review panel lists the same). A replaced
    reading's old confidence no longer counts. Empty when the scan is sure."""
    if not isinstance(source, dict):
        return []
    flags = [str(issue) for issue in source.get('issues') or []]
    confidence = source.get('confidence')
    if (isinstance(confidence, (float, int)) and confidence < LOW_CONFIDENCE
            and not source.get('corrected_by_user')):
        flags.append(f'OCR confidence {confidence:.0f}: compare with original scan')
    return flags


def findings(bundle):
    """Turn extraction provenance into actionable, located review items."""
    result, seen = [], set()
    for sheet, rows in (bundle or {}).get('sources', {}).items():
        for r, row in enumerate(rows):
            for c, source in enumerate(row):
                if not source:
                    continue
                issues = list(source.get('issues', []))
                confidence = source.get('confidence')
                if isinstance(confidence, (float, int)) and confidence < LOW_CONFIDENCE:
                    issues.append(f'OCR confidence {confidence:.0f}: compare with original scan')
                for message in issues:
                    key = (sheet, r, str(message))
                    if key in seen:
                        continue
                    seen.add(key)
                    lower = str(message).lower()
                    kind = ('required_missing' if 'missing' in lower else 'reconciliation' if
                            any(s in lower for s in ('count', 'total', 'reconcil')) else
                            'ocr_confidence' if 'confidence' in lower else 'ambiguous')
                    item = dict(id=f'{sheet}:{r}:{c}:{message}', kind=kind, message=str(message),
                                sheet=sheet, row=r + 1, column=c, page=source.get('page'),
                                bbox=source.get('bbox'), action='Compare original; draw a region to retry or resolve manually')
                    record = _record_of(bundle, sheet, r + 1)
                    if record:
                        item.update(record=record[1], record_label=f'{record[0]} {record[1]}')
                    cells = bundle.get('sheets', {}).get(sheet, [])
                    if r + 1 < len(cells) and c < len(cells[r + 1]):
                        item['value'] = str(cells[r + 1][c])
                    result.append(item)
    result = _merge_missing_fields(_merge_grid_findings(result))
    for i, message in enumerate((bundle or {}).get('warnings', [])):
        result.append(dict(id=f'warning:{i}:{message}', kind='document_warning', message=str(message),
                           action='Inspect original PDF; confidence does not establish completeness'))
    return result


def retry(path, region, cancel=None, recognize=None, *, fallback=None, call_timeout=15, timeout=90):
    """Render original scan unconditionally, including PDFs with digital OCR words.

    No Qt document is shared with the worker. Tesseract is bounded/cancellable.
    Rotation is already applied by get_pixmap; no second rotation is performed.
    """
    import time
    import fitz
    from PIL import Image
    from tableocr import Budget, Options, tesseract
    recognize = recognize or tesseract
    budget = Budget(Options(max_calls=100, timeout=timeout, call_timeout=call_timeout), cancel)
    with fitz.open(path) as doc:
        if type(region.get('page')) is not int or not 0 <= region['page'] < len(doc):
            raise ValueError('Invalid page')
        page = doc[region['page']]
        validate_region(region, page.rect.width, page.rect.height)
        if region['kind'] == 'ignore':
            raise ValueError('Ignored regions are not sent to OCR')
        budget.check()
        # get_pixmap clips in displayed coordinates (page.rect), including rotation.
        clip = fitz.Rect(region['bbox'])
        scale = budget.options.dpi / 72
        pixels = math.ceil(clip.width * scale) * math.ceil(clip.height * scale)
        if pixels > budget.options.max_pixels:
            raise ValueError('Region exceeds 40 million pixel limit; draw a smaller region')
        pix = page.get_pixmap(dpi=budget.options.dpi, clip=clip, colorspace=fitz.csGRAY, alpha=False)
        image = Image.frombytes('L', (pix.width, pix.height), pix.samples)
        x0, y0, x1, y1 = region['bbox']
        xs = [x0, *region.get('columns', []), x1] if region['kind'] == 'table' else [x0, x1]
        ys = [y0, *region.get('rows', []), y1] if region['kind'] == 'table' else [y0, y1]
        rows, confidence = [], []
        fallback_budget = None
        fallback_attempts = 0
        fallback_notes = []
        fallback_failed = False
        fallback_skipped = 0
        for top, bottom in zip(ys, ys[1:]):
            row = []
            for left, right in zip(xs, xs[1:]):
                budget.check()
                crop = image.crop((round((left-x0)*image.width/(x1-x0)), round((top-y0)*image.height/(y1-y0)),
                                   round((right-x0)*image.width/(x1-x0)), round((bottom-y0)*image.height/(y1-y0))))
                # Header/totals are explicit semantic roles, never digit-only OCR.
                role = region.get('role', region['kind'])
                row_index = len(rows)
                if row_index in region.get('header_rows', []):
                    role = 'header'
                elif row_index in region.get('totals_rows', []) or (
                        -1 in region.get('totals_rows', []) and row_index == len(ys)-2):
                    role = 'totals'
                psm = 7 if role == 'header' else 6
                words = recognize(crop, budget, psm=psm)
                text = ' '.join(w['text'] for w in words).strip()
                scores = [w['confidence'] for w in words]
                if fallback is not None and (not text or min(scores, default=0) < 70):
                    if fallback_budget is None:
                        fallback_budget = Budget(Options(max_calls=3, timeout=90, call_timeout=45), cancel)
                    if fallback_failed or fallback_attempts >= fallback_budget.options.max_calls:
                        fallback_skipped += 1
                    else:
                        location = f'Row {row_index + 1}, column {len(row) + 1}'
                        fallback_attempts += 1
                        started = time.monotonic()
                        try:
                            fallback_budget.check()
                            alternative = ' '.join(w['text'] for w in fallback(crop, fallback_budget, psm=psm)).strip()
                            fallback_budget.check()
                        except Exception as error:
                            fallback_failed = True
                            fallback_notes.append(f'{location}: Florence unavailable ({error}); kept Tesseract.')
                        else:
                            if alternative:
                                fallback_notes.append(f'{location}: Florence proposal (unverified); '
                                                      f'Tesseract: {text or "[blank]"}.')
                                text, scores = alternative, []
                            else:
                                fallback_notes.append(f'{location}: Florence returned no text; kept Tesseract.')
                        finally:
                            budget.deadline += time.monotonic() - started
                        budget.check()
                row.append(text)
                confidence.extend(scores)
            rows.append(row)
        budget.check()
        roles = [region.get('role', region['kind']) for _ in rows]
        for index in region.get('header_rows', []):
            if type(index) is int and 0 <= index < len(roles):
                roles[index] = 'header'
        for index in region.get('totals_rows', []):
            if type(index) is int and -len(roles) <= index < len(roles):
                roles[index] = 'totals'
        if fallback_skipped:
            fallback_notes.append(f'Florence skipped {fallback_skipped} more cell(s) after a limit or error.')
        warning = 'Confidence is not completeness. Compare every proposed cell with the original scan.'
        if fallback_notes:
            warning += '\n' + '\n'.join(fallback_notes)
        return dict(rows=rows, role=region.get('role', region['kind']), row_roles=roles,
                    confidence=min(confidence) if confidence and not fallback_notes else None,
                    warning=warning)
