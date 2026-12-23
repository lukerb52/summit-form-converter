"""Opt-in bounded image-grid OCR; all exported boxes are in displayed PDF points.

No numeric whitelist: even apparent numeric cells may contain annotations.
"""
from __future__ import annotations

import argparse
import csv
import io
import math
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from processcontrol import run_process

# The scan resolutions offered to the user. AUTO_DPI is a selection sentinel,
# never a render resolution: Options still rejects anything outside 300-400.
DPI_CHOICES = (300, 350, 400)
AUTO_DPI = 0

# Text-recognition modes. False/True stay as they were so stored settings and
# the worker command line keep working; AUTO_RECOGNITION runs both and keeps
# whichever result scores better.
AUTO_RECOGNITION = 'auto'
# Experimental: table-aware OCR with the local Florence-2 model reading crops.
# Never part of Auto; it runs only when chosen explicitly.
FLORENCE_RECOGNITION = 'florence'
FLORENCE_DPI = 300  # Auto scan resolution would triple an already slow run


@dataclass
class Options:
    dpi: int = 350
    max_pixels: int = 40_000_000  # per page; checked BEFORE rendering
    max_document_pixels: int = 200_000_000
    max_calls: int = 600
    timeout: float = 180
    call_timeout: float = 20
    max_pages: int = 100

    def __post_init__(self):
        if not 300 <= self.dpi <= 400:
            raise ValueError('Table OCR DPI must be between 300 and 400')
        if min(self.max_pixels, self.max_document_pixels, self.max_calls,
               self.timeout, self.call_timeout, self.max_pages) <= 0:
            raise ValueError('Table OCR limits must be positive')


def dependencies():
    try:
        import fitz
        import cv2
        import numpy as np
        from PIL import Image
    except ImportError as error:
        raise RuntimeError('Table-aware OCR requires PyMuPDF, Pillow and OpenCV: '
                           'install pip install "summit-form-converter[table-ocr]"') from error
    if not shutil.which('tesseract'):
        raise RuntimeError('Table-aware OCR requires the tesseract executable on PATH; '
                           'install tesseract-ocr (and its English language data).')
    return fitz, cv2, np, Image


class Budget:
    def __init__(self, options, cancel=None):
        self.options = options
        self.cancel = cancel or (lambda: False)
        self.deadline = time.monotonic() + options.timeout
        self.calls = 0
        self.pixels = 0

    def check(self):
        if self.cancel():
            raise RuntimeError('Table OCR cancelled')
        if time.monotonic() >= self.deadline:
            raise RuntimeError('Table OCR document timeout exceeded; split the PDF')

    def call(self):
        self.check()
        if self.calls >= self.options.max_calls:
            raise RuntimeError('Table OCR call limit exceeded; split the PDF or increase max_calls')
        self.calls += 1


def tesseract(image, budget, psm=6, osd=False):
    """One cancellable subprocess. Temporary image removed on every exit path."""
    budget.call()
    with tempfile.TemporaryDirectory(prefix='summit-table-ocr-') as directory:
        path = str(Path(directory) / 'region.png')
        image.save(path)
        command = ['tesseract', path, 'stdout', '--psm', '0' if osd else str(psm)]
        if not osd:
            command += ['tsv']
        def check_budget():
            budget.check()
            return False

        process = run_process(command, cancel=check_budget,
                              timeout=min(budget.options.call_timeout,
                                          max(0, budget.deadline - time.monotonic())),
                              label='Table OCR region')
        output, errors = process.stdout, process.stderr
        if osd:
            # Sparse pages often have insufficient text for OSD: retain orientation.
            match = re.search(r'Rotate: (\d+)', output)
            confidence = re.search(r'Orientation confidence: ([\d.]+)', output)
            return int(match[1]) if match and confidence and float(confidence[1]) >= 2 else 0
        if process.returncode:
            raise RuntimeError('Tesseract failed: ' + errors[-1200:])
        words = []
        # Tesseract TSV has no quoting. A recognized inch mark such as 9" must not
        # open a CSV quote, or every following row is swallowed into one word.
        for row in csv.DictReader(io.StringIO(output), delimiter='\t', quoting=csv.QUOTE_NONE):
            value = (row.get('text') or '').strip()
            confidence = float(row.get('conf', -1))
            if value and confidence >= 0:
                x, y, w, h = (int(row[k]) for k in ('left', 'top', 'width', 'height'))
                words.append({'text': value, 'confidence': confidence,
                              'bbox': [x, y, x + w, y + h]})
        return words


def corrected(image, budget, cv2, np, Image, recognize):
    """Return image and homogeneous original-pixel -> corrected-pixel transform."""
    # OSD does not need full-resolution input; bound its internal allocations.
    preview = image.copy()
    preview.thumbnail((1600, 1600))
    angle = recognize(preview, budget, osd=True)
    h, w = image.height, image.width
    rotation = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1)
    # Expand rather than clipping a portrait page during quarter turns.
    nw = int(round(abs(rotation[0, 0]) * w + abs(rotation[0, 1]) * h))
    nh = int(round(abs(rotation[1, 0]) * w + abs(rotation[1, 1]) * h))
    rotation[:, 2] += [(nw - w) / 2, (nh - h) / 2]
    first = cv2.warpAffine(np.asarray(image), rotation, (nw, nh), borderValue=255)
    mask = cv2.threshold(first, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    segments = cv2.HoughLinesP(mask, 1, np.pi / 1800, threshold=80,
                              minLineLength=max(40, min(nw, nh) // 8), maxLineGap=15)
    angles = []
    if segments is not None:
        for x0, y0, x1, y1 in segments.reshape(-1, 4):
            a = math.degrees(math.atan2(y1 - y0, x1 - x0))
            a = (a + 45) % 90 - 45
            if abs(a) <= 12:
                angles.append(a)
    skew = float(np.median(angles)) if angles else 0.0
    deskew = cv2.getRotationMatrix2D((nw / 2, nh / 2), skew, 1)
    # Expand deskew too, keeping edge headers intact.
    dw = int(math.ceil(abs(deskew[0, 0]) * nw + abs(deskew[0, 1]) * nh))
    dh = int(math.ceil(abs(deskew[1, 0]) * nw + abs(deskew[1, 1]) * nh))
    deskew[:, 2] += [(dw - nw) / 2, (dh - nh) / 2]
    result = cv2.warpAffine(first, deskew, (dw, dh), borderValue=255)
    matrix = np.vstack([deskew, [0, 0, 1]]) @ np.vstack([rotation, [0, 0, 1]])
    return Image.fromarray(result), matrix, {'rotation': angle, 'skew': skew}


def grid_regions(image, cv2, np, diagnostics=None):
    """Find local ruled matrices, never turn text baselines into cell borders.

    Local contrast preserves faint scan rules that a global Otsu threshold drops.
    Short directional closing repairs small gaps before long-rule opening. Work
    per connected rule network: page-wide projections miss small boxed matrices
    and incorrectly combine unrelated tables. Every returned cell needs four
    supported sides, not just dark pixels at presumed intersections.
    """
    gray = np.asarray(image)
    binary = cv2.threshold(gray, 0, 255,
                           cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    h, w = binary.shape
    local = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                 cv2.THRESH_BINARY_INV, 51, 7)
    ink = cv2.bitwise_or(binary, local)
    masks = []
    for length, gap in [((max(20, w // 60), 1), (max(3, w // 350), 1)),
                        ((1, max(20, h // 60)), (1, max(3, h // 350)))]:
        joined = cv2.morphologyEx(ink, cv2.MORPH_CLOSE,
                                  cv2.getStructuringElement(cv2.MORPH_RECT, gap))
        masks.append(cv2.morphologyEx(joined, cv2.MORPH_OPEN,
                                     cv2.getStructuringElement(cv2.MORPH_RECT, length)))
    horizontal, vertical = masks

    def centers(values, threshold):
        indices = np.flatnonzero(values > threshold)
        groups = []
        for index in indices:
            if not groups or index > groups[-1][-1] + 3:
                groups.append([])
            groups[-1].append(int(index))
        return [round(sum(group) / len(group)) for group in groups]

    network = cv2.dilate(cv2.bitwise_or(horizontal, vertical),
                         cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))
    _, _, components, _ = cv2.connectedComponentsWithStats(network)
    best = []
    candidates = 0
    for left, top, width, height, area in components[1:]:
        left, top, width, height = map(int, (left, top, width, height))
        if width < max(40, w // 30) or height < max(40, h // 30):
            continue
        xs = [left + x for x in centers(np.count_nonzero(
            vertical[top:top+height, left:left+width], axis=0), height * .45)]
        ys = [top + y for y in centers(np.count_nonzero(
            horizontal[top:top+height, left:left+width], axis=1), width * .45)]
        if len(xs) < 3 or len(ys) < 3:
            continue
        candidates += 1

        def supported(mask, x0, y0, x1, y1, axis):
            part = mask[max(0, y0):min(h, y1), max(0, x0):min(w, x1)]
            return part.size > 0 and float(np.any(part, axis=axis).mean()) >= .65

        cells = []
        for row, (y0, y1) in enumerate(zip(ys, ys[1:])):
            for col, (x0, x1) in enumerate(zip(xs, xs[1:])):
                if x1 - x0 <= 8 or y1 - y0 <= 8:
                    continue
                if (all(supported(horizontal, x0, y-3, x1+1, y+4, 0) for y in (y0, y1))
                        and all(supported(vertical, x-3, y0, x+4, y1+1, 1) for x in (x0, x1))):
                    cells.append((x0+3, y0+3, x1-3, y1-3, row, col))
        # A partial network must not silently create rectangular missing cells.
        if len(cells) == (len(xs)-1) * (len(ys)-1) and len(cells) > len(best):
            best = cells
    if diagnostics is not None:
        diagnostics.update(horizontal_peak=int(np.count_nonzero(horizontal, axis=1).max()),
                           vertical_peak=int(np.count_nonzero(vertical, axis=0).max()),
                           rule_candidates=candidates, detected_cells=len(best),
                           grid_reason='four-sided ruled matrix' if best else
                           'No complete local matrix with three rules per axis and supported cell sides')
    return best, binary

def aligned_regions(words):
    """Annotate repeated text anchors; never infer blank cells or numeric roles.

    Only similarly aligned tokens repeated on at least three separate baselines
    qualify. This is evidence of alignment, not proof of a table or its schema.
    Headers/axes therefore remain unknown until an explicit pack interprets them.
    """
    if not words:
        return {'aligned_rows': 0, 'aligned_columns': 0}
    heights = sorted(w['bottom'] - w['top'] for w in words)
    tolerance = max(2., heights[len(heights)//2] * .45)
    rows = []
    for word in sorted(words, key=lambda w: (w['top'], w['x0'])):
        center = (word['top'] + word['bottom']) / 2
        if not rows or abs(center - rows[-1][0]) > tolerance:
            rows.append((center, []))
        rows[-1][1].append(word)
    anchors = []
    for row_index, (_, row) in enumerate(rows):
        for word in row:
            match = next((a for a in anchors if abs(a[0] - word['x0']) <= tolerance), None)
            if match is None:
                match = [word['x0'], set(), []]
                anchors.append(match)
            match[1].add(row_index)
            match[2].append((row_index, word))
    anchors = sorted((a for a in anchors if len(a[1]) >= 3), key=lambda a: a[0])
    eligible = {r for r in range(len(rows))
                if sum(r in a[1] for a in anchors) >= 3}
    if len(anchors) < 3 or len(eligible) < 3:
        return {'aligned_rows': 0, 'aligned_columns': 0}
    for col, (_, _, items) in enumerate(anchors):
        for row, word in items:
            if row in eligible:
                word.update(aligned_row=row, aligned_column=col,
                            ocr_role='header_or_unknown')
    return {'aligned_rows': len(eligible), 'aligned_columns': len(anchors)}


# Line-printer reports draw their tables with punctuation: rows of '.' and
# columns of ':'. Runs at least this long are ruling, not text.
DOTTED_ROW_DOTS = 12
DOTTED_COLUMN_COLONS = 7
# More specks than this is noise or halftone, not dotted ruling: leave the page.
MAX_DOT_MARKS = 6000


def _runs(marks, along, across, reach, tolerance=3.):
    """Chains of marks along one axis: each next mark at most `reach` further along
    and `tolerance` across, so a slightly slanted rule still forms one chain."""
    chains, active = [], []
    for mark in sorted(marks, key=along):
        active = [chain for chain in active if along(mark) - along(chain[-1]) <= reach]
        drift, best = min(((abs(across(mark) - across(chain[-1])), chain) for chain in active),
                          key=lambda item: item[0], default=(None, None))
        if best is not None and drift <= tolerance:
            best.append(mark)
        else:
            chains.append([mark])
            active.append(chains[-1])
    return chains


def erase_dotted_rules(image, cv2, np, Image):
    """Erase table rules typed with punctuation; return the image and pixels erased.

    OCR reads the '.' and ':' of a line-printer table as stray characters between
    the values ('3', 'i', '%'), so they go before reading. Only a table ruled that
    way is touched: rows of dots together with columns of colons (pairs of dots,
    one above the other). Dot leaders or halftone specks alone are left, and
    single dots never form a column, so decimal points aligned in a price column
    stay. Colons on a rule's column between the outer dotted rows (on subtotal
    rows) go too. Nothing is drawn in their place.
    """
    gray = np.array(image)
    binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    count, labels, boxes, centers = cv2.connectedComponentsWithStats(binary, connectivity=8)
    if count < 2:
        return image, 0
    text = max(12., float(np.percentile(boxes[1:, cv2.CC_STAT_HEIGHT], 90)))

    def x(index):
        return centers[index][0]

    def y(index):
        return centers[index][1]

    dots, strokes = [], []
    for index in range(1, count):
        width, height = boxes[index, cv2.CC_STAT_WIDTH], boxes[index, cv2.CC_STAT_HEIGHT]
        if width > text * .35:
            continue
        if height <= text * .35 and .4 <= width / max(height, 1) <= 2.5:
            dots.append(index)
        elif text * .55 <= height <= text * .85 and height >= 2 * width:
            strokes.append(index)
    if not dots or len(dots) + len(strokes) > MAX_DOT_MARKS:
        return image, 0
    # A colon whose two dots ran together is one short stroke; an inch or quote
    # mark is two strokes side by side, and never part of the ruling.
    colons = [(x(index), y(index), (index,)) for index in strokes
              if not any(other != index and abs(y(other) - y(index)) <= text * .15
                         and abs(x(other) - x(index)) <= text * .5 for other in strokes)]
    paired, by_y = set(), sorted(dots, key=y)
    for position, upper in enumerate(by_y):
        if upper in paired:
            continue
        for lower in by_y[position + 1:]:
            if y(lower) - y(upper) > text * .6:
                break
            if lower not in paired and y(lower) > y(upper) + 1 and abs(x(lower) - x(upper)) <= 3:
                paired.update((upper, lower))
                colons.append(((x(upper) + x(lower)) / 2, (y(upper) + y(lower)) / 2, (upper, lower)))
                break

    def spaced(run, along, pitch):
        """Typed marks sit a character or a line apart; halftone dots and specks are dense."""
        gaps = [b - a for a, b in zip(map(along, run), map(along, run[1:]))]
        return float(np.median(gaps)) >= pitch

    erase, rows, columns = set(), [], []
    for run in _runs(dots, x, y, text * 2.2):  # bridges a single missing dot
        if len(run) >= DOTTED_ROW_DOTS and spaced(run, x, text * .5):
            erase.update(run)
            rows.append(y(run[0]))
    for run in _runs(colons, lambda c: c[1], lambda c: c[0], text * 2):
        if len(run) >= DOTTED_COLUMN_COLONS and spaced(run, lambda c: c[1], text * .8):
            erase.update(index for colon in run for index in colon[2])
            columns.append(float(np.median([colon[0] for colon in run])))
    if not (rows and columns):
        return image, 0  # not a table typed with punctuation
    top, bottom = min(rows) - text, max(rows) + text
    erase.update(index for cx, cy, parts in colons for index in parts
                 if top <= cy <= bottom and any(abs(cx - c) <= 4 for c in columns))
    mask = cv2.dilate(np.isin(labels, sorted(erase)).astype(np.uint8),
                      np.ones((3, 3), np.uint8)).astype(bool)
    gray[mask] = 255
    return Image.fromarray(gray), int(mask.sum())


def map_word(word, origin, inverse, scale_x, scale_y, width, height, np):
    x0, y0, x1, y1 = word['bbox']
    points = np.array([[x0 + origin[0], y0 + origin[1], 1],
                       [x1 + origin[0], y0 + origin[1], 1],
                       [x1 + origin[0], y1 + origin[1], 1],
                       [x0 + origin[0], y1 + origin[1], 1]]) @ inverse.T
    return {'text': word['text'], 'confidence': word['confidence'],
            'x0': max(0., min(width, float(points[:, 0].min() * scale_x))),
            'x1': max(0., min(width, float(points[:, 0].max() * scale_x))),
            'top': max(0., min(height, float(points[:, 1].min() * scale_y))),
            'bottom': max(0., min(height, float(points[:, 1].max() * scale_y)))}


def extract(path, options=None, cancel=None, recognize=tesseract, page_numbers=None,
            fallback=None, fallback_options=None, reread=False, reread_options=None):
    """Table-aware OCR. `reread` and `fallback`, when given, revisit only uncertain words.

    `reread`: Tesseract reads each uncertain word again from a tight crop (what
    **Run Tesseract on Selected** does by hand) and its reading replaces the
    word only when it is confident. `fallback`: Florence-2 then gives a second
    opinion on words that are still uncertain; it never overwrites Tesseract.
    Both run before packs parse the page, so totals reconcile on the result.
    """
    options = options or Options()
    fitz, cv2, np, Image = dependencies()
    budget = Budget(options, cancel)
    fallback_budget = Budget(fallback_options or Options(dpi=options.dpi), cancel) if fallback else None
    fallback_stats = {'attempted': 0, 'agreed': 0, 'disagreed': 0, 'proposed': 0, 'rejected': 0,
                      'skipped': 0, 'errors': [], 'readings': []}
    reread_budget = Budget(reread_options or Options(dpi=options.dpi, max_calls=600, timeout=300),
                           cancel) if reread else None
    reread_stats = {'attempted': 0, 'replaced': 0, 'confirmed': 0, 'unchanged': 0, 'skipped': 0}
    keep_crops = fallback_budget is not None or reread_budget is not None
    pages, tables, metrics = [], [], []
    page_order, deferred = [], []
    partial_layer_pages = []
    with fitz.open(path) as document:
        if len(document) > options.max_pages:
            raise RuntimeError('Table OCR page limit exceeded; split the PDF')
        selected = list(range(len(document))) if page_numbers is None else list(page_numbers)
        if len(selected) > options.max_pages or any(type(n) is not int or not 0 <= n < len(document) for n in selected):
            raise ValueError('Invalid table OCR pilot page selection')
        for number in selected:
            page = document[number]
            budget.check()
            width, height = page.rect.width, page.rect.height
            digital = page.get_text('words')
            if digital:
                # An image plus a sparse text layer is suspicious, not proof of completeness.
                # Keep existing digital extraction behavior; expose an actionable retry warning.
                if page.get_images() and (len(digital) < 40 or
                        sum(max(0, w[2]-w[0]) * max(0, w[3]-w[1]) for w in digital) < width * height * 0.015):
                    partial_layer_pages.append(number + 1)
                # PyMuPDF text coordinates are unrotated; consumers use displayed coordinates.
                words = []
                for x0, y0, x1, y1, value, *_ in digital:
                    rect = fitz.Rect(x0, y0, x1, y1) * page.rotation_matrix
                    words.append(dict(text=value, x0=rect.x0, x1=rect.x1,
                                      top=rect.y0, bottom=rect.y1))
                pages.append(dict(width=width, height=height, words=words))
                metrics.append({'mode': 'digital', 'words': len(words)})
                page_order.append(number)
                continue
            estimate = math.ceil(width * options.dpi / 72) * math.ceil(height * options.dpi / 72)
            budget.pixels += estimate
            if estimate > options.max_pixels or budget.pixels > options.max_document_pixels:
                raise RuntimeError('Table OCR pixel limit exceeded; split PDF or lower DPI (minimum 300)')
            pix = page.get_pixmap(dpi=options.dpi, colorspace=fitz.csGRAY, alpha=False)
            original_size = (pix.width, pix.height)
            image = Image.frombytes('L', original_size, pix.samples)
            image, matrix, stats = corrected(image, budget, cv2, np, Image, recognize)
            image, stats['dotted_rule_pixels'] = erase_dotted_rules(image, cv2, np, Image)
            inverse = np.linalg.inv(matrix)
            regions, binary = grid_regions(image, cv2, np, stats)
            grid = bool(regions)
            if not grid:
                # Small overlapping horizontal strips rather than whole-page OCR alone.
                regions = [(0, y, image.width, min(image.height, y + 700), -1, -1)
                           for y in range(0, image.height, 650)]
            elif len(regions) > options.max_calls - budget.calls:
                raise RuntimeError('Detected grid exceeds OCR call limit; split PDF or increase max_calls')
            cells = {}
            if grid:
                # Titles and axes outside the ruled area must reach pack recognition too.
                x0 = max(0, min(r[0] for r in regions) - 4)
                y0 = max(0, min(r[1] for r in regions) - 4)
                x1 = min(image.width, max(r[2] for r in regions) + 4)
                y1 = min(image.height, max(r[3] for r in regions) + 4)
                margins = [(0, 0, image.width, y0), (0, y1, image.width, image.height),
                           (0, y0, x0, y1), (x1, y0, image.width, y1)]
                for l, t, r, b in margins:
                    if r - l > 8 and b - t > 8:
                        regions.extend((l, y, r, min(b, y + 700), -1, -1)
                                       for y in range(t, b, 650))
            region_results = []
            for left, top, right, bottom, row, col in regions:
                budget.check()
                crop = image.crop((left, top, right, bottom))
                # Blank cells stay blank. Never manufacture a zero or fill missing digits.
                if np.count_nonzero(binary[top:bottom, left:right]) < 5:
                    if row >= 0:
                        cells[row, col] = ''
                    continue
                raw = recognize(crop, budget, psm=6)
                if row < 0:
                    # A strip edge inside the page cuts through any line it crosses.
                    _mark_strip_edges(raw, cut_top=top > 0, cut_bottom=bottom < image.height,
                                      height=bottom - top)
                region_results.append((left, top, row, col, crop if keep_crops else None, raw))
            # Pages are assembled after every page is read, so the second opinion
            # can rank uncertain words across the whole document, not per page.
            deferred.append((number, width, height, grid, regions, cells, stats, inverse,
                             original_size, region_results))
        everything = [r for page in deferred for r in page[-1]]
        if reread_budget is not None:
            _tesseract_reread(everything, Image, recognize, reread_budget, budget, reread_stats)
        if fallback_budget is not None:
            _reread_uncertain(everything, Image, fallback, fallback_budget, budget, fallback_stats)
        for (number, width, height, grid, regions, cells, stats, inverse, original_size,
             region_results) in deferred:
            words, occupied = [], set()
            for left, top, row, col, _, raw in region_results:
                value = ' '.join(w['text'] for w in raw)
                role = 'header_or_unknown' if row <= 0 or col <= 0 else (
                    'numeric' if raw and all(re.fullmatch(r'[+\-−]?[\d,.]+%?', w['text'])
                                             and w['confidence'] >= 70 for w in raw) else 'unknown')
                if row >= 0:
                    cells[row, col] = value
                for item in raw:
                    mapped = map_word(item, (left, top), inverse,
                                      width / original_size[0], height / original_size[1], width, height, np)
                    mapped['ocr_role'] = role
                    for key in ('ocr_fallback', 'ocr_alternative', 'ocr_confirmed', 'ocr_reread'):
                        if item.get(key):
                            mapped[key] = item[key]
                    if item.get('strip_edge'):
                        mapped['_strip_edge'] = True
                    key = (mapped['text'], round(mapped['x0']), round(mapped['top']))
                    if key not in occupied:
                        occupied.add(key)
                        words.append(mapped)
            if not grid:
                # Strips overlap by 50 px, so words there are read twice, often once
                # well and once garbled. Keep the more confident reading of each spot.
                words = _dedupe_overlapping(words)
                stats.update(aligned_regions(words))
                stats['alignment_reason'] = (
                    'Repeated text anchors only; no inferred cells, blanks, digits or quantity roles'
                    if stats['aligned_rows'] else
                    'Insufficient repeated anchors for conservative row/column segmentation')
            for word in words:
                word.pop('_strip_edge', None)
            if grid:
                tables.append([[cells.get((r, c), '') for c in range(max(k[1] for k in cells) + 1)]
                               for r in range(max(k[0] for k in cells) + 1)])
            pages.append(dict(width=width, height=height, words=words))
            metrics.append(dict(stats, mode='grid' if grid else 'region_fallback',
                                regions=len(regions), words=len(words)))
            page_order.append(number)
    # Digital pages were appended as they were met; restore document order.
    order = sorted(range(len(pages)), key=lambda i: page_order[i])
    pages, metrics = [pages[i] for i in order], [metrics[i] for i in order]
    warnings = ['OCR is uncertain; review every value against original PDF.'] + [
        f'Page {n}: suspicious partial digital text layer over an image; draw a region and retry original scan. Digital text is not evidence of completeness.'
        for n in partial_layer_pages]
    if reread_budget is not None:
        warnings.append(f"Tesseract re-read {reread_stats['attempted']} uncertain word(s) on their own: "
                        f"{reread_stats['replaced']} corrected, {reread_stats['confirmed']} confirmed, "
                        f"{reread_stats['unchanged']} still uncertain."
                        + (f" {reread_stats['skipped']} skipped (limit)." if reread_stats['skipped'] else ''))
    if fallback_budget is not None:
        warnings.append(_fallback_summary(fallback_stats))
    return pages, tables, {'pages': metrics, 'calls': budget.calls, 'pixels': budget.pixels,
                           'dpi': options.dpi, 'fallback': fallback_stats if fallback else None,
                           'reread': reread_stats if reread else None,
                           'warnings': warnings}


def _mark_strip_edges(words, *, cut_top, cut_bottom, height, margin=2):
    """Flag words touching a strip edge that cuts the page: they may be cut off."""
    for word in words:
        y0, y1 = word['bbox'][1], word['bbox'][3]
        if (cut_top and y0 <= margin) or (cut_bottom and y1 >= height - margin):
            word['strip_edge'] = True


def _dedupe_overlapping(words):
    """Drop a word when a better reading covers the same spot.

    Strips overlap, so a line near a strip edge is read twice: cut off in one
    strip and whole in the next. A cut-off reading never beats a whole one,
    however confident; otherwise the more confident word wins.
    """
    def area(w):
        return max(0., w['x1'] - w['x0']) * max(0., w['bottom'] - w['top'])

    kept = []
    for word in sorted(words, key=lambda w: (bool(w.get('_strip_edge')), -w['confidence'])):
        duplicate = False
        for other in kept:
            overlap = (max(0., min(word['x1'], other['x1']) - max(word['x0'], other['x0'])) *
                       max(0., min(word['bottom'], other['bottom']) - max(word['top'], other['top'])))
            if overlap and overlap >= 0.5 * min(area(word), area(other)):
                duplicate = True
                break
        if not duplicate:
            kept.append(word)
    return sorted(kept, key=lambda w: (w['top'], w['x0']))


def _tesseract_reread(region_results, Image, recognize, reread_budget, budget, stats):
    """Read each uncertain word again on its own, as the manual re-read button does.

    Tesseract reads a word far better from a tight crop than from a wide strip of
    the page. The new reading replaces the word only when it is confident (70+)
    and a single token; otherwise the original stays, still flagged for review.
    Agreement with higher confidence confirms the word. Geometry is unchanged.
    """
    candidates = [(_priority(w['text']), w['confidence'], index, w)
                  for index, (*_, crop, raw) in enumerate(region_results)
                  for w in raw if w['confidence'] < 70 and crop is not None]
    candidates.sort(key=lambda c: (c[0], c[1]))
    for _, _, index, word in candidates:
        if reread_budget.calls >= reread_budget.options.max_calls:
            stats['skipped'] += 1
            continue
        crop, raw = region_results[index][4], region_results[index][5]
        stats['attempted'] += 1
        started = time.monotonic()
        try:
            words = recognize(_tight_crop(crop, word['bbox'], Image), reread_budget, psm=7)
        except RuntimeError:
            budget.check()  # Cancellation still stops the whole extraction.
            stats['skipped'] += 1
            continue
        finally:
            budget.deadline += time.monotonic() - started
        text = ' '.join(w['text'] for w in words).strip()
        confidence = min((w['confidence'] for w in words), default=0)
        if not text or len(words) != 1 or confidence < 70 or confidence <= word['confidence']:
            stats['unchanged'] += 1
            continue
        if text == word['text']:
            raw[raw.index(word)] = dict(word, confidence=confidence)
            stats['confirmed'] += 1
        elif _numeric(word['text']) and not _numeric(text):
            stats['unchanged'] += 1  # a digit read as a letter ('1' -> 'l') is not a correction
        elif word['text'][-1:] in ':.,' and text[-1:] not in ':.,' and text == word['text'][:-1]:
            stats['unchanged'] += 1  # only trailing punctuation differs: keep the printed form
        else:
            raw[raw.index(word)] = dict(word, text=text, confidence=confidence, ocr_reread=word['text'])
            stats['replaced'] += 1


def _tight_crop(crop, bbox, Image):
    """The word with a small margin, on a white border (Tesseract wants quiet edges)."""
    x0, y0, x1, y1 = bbox
    pad = max(3, round((y1 - y0) * 0.25))
    piece = crop.crop((max(0, x0 - pad), max(0, y0 - pad), min(crop.width, x1 + pad), min(crop.height, y1 + pad)))
    border = 12
    canvas = Image.new(piece.mode, (piece.width + 2 * border, piece.height + 2 * border), 255)
    canvas.paste(piece, (border, border))
    return canvas


def _numeric(text):
    """Mostly digits: a quantity, ID or fraction rather than a word."""
    chars = [c for c in text if c.isalnum()]
    return bool(chars) and sum(c.isdigit() for c in chars) * 2 >= len(chars)


def _priority(text):
    """0: a bare number (ID, quantity, thickness); 1: mixed digits; 2: words.

    Dates, prices and URLs with punctuation are tier 1; plain digits such as
    bundle IDs and board feet, which packs read directly, come first.
    """
    core = text.strip('.,:;')
    if core and all(c.isdigit() or c in '/,' for c in core) and any(c.isdigit() for c in core):
        return 0
    return 1 if _numeric(text) else 2


def _word_crop(crop, bbox, Image):
    """The word plus a margin, on white, at most 2:1 wide (Florence squares its input)."""
    x0, y0, x1, y1 = bbox
    height = max(1, y1 - y0)
    pad = max(6, round(height * 0.4))
    box = (max(0, x0 - pad), max(0, y0 - pad), min(crop.width, x1 + pad), min(crop.height, y1 + pad))
    piece = crop.crop(box)
    canvas = Image.new(piece.mode, (piece.width, max(piece.height, piece.width // 2)), 255)
    canvas.paste(piece, (0, (canvas.height - piece.height) // 2))
    return canvas


def _reread_uncertain(region_results, Image, fallback, fallback_budget, budget, stats):
    """Get a second opinion on uncertain words (and inked cells read as nothing).

    Measured on a real scan, Florence-2 misreads digits often enough that it must
    never overwrite Tesseract: '14712' became '1472'. So:
    - agreement confirms the word (two engines read the same text), lifting its
      confidence to the review threshold;
    - disagreement keeps Tesseract's text and records Florence's reading as an
      alternative for the reviewer;
    - an inked ruled cell Tesseract read as nothing gets Florence's reading as a
      flagged proposal (confidence 0), since there is nothing to keep.
    Confident words are never sent. Numbers go first, lowest confidence first.
    """
    candidates = []
    for index, (left, top, row, col, crop, raw) in enumerate(region_results):
        if not raw:
            if row >= 0:
                candidates.append((0, -1.0, index, None))
            continue
        for word in raw:
            if word['confidence'] < 70:
                candidates.append((_priority(word['text']), word['confidence'], index, word))
    # IDs and quantities first; within a tier, the least confident first. On a
    # real packet most uncertain words are letterhead and boilerplate, which
    # otherwise used up the budget before the misread bundle IDs were reached.
    candidates.sort(key=lambda c: (c[0], c[1]))
    for _, _, index, word in candidates:
        if stats['errors'] or fallback_budget.calls >= fallback_budget.options.max_calls:
            stats['skipped'] += 1
            continue
        crop, raw = region_results[index][4], region_results[index][5]
        piece = crop if word is None else _word_crop(crop, word['bbox'], Image)
        stats['attempted'] += 1
        started = time.monotonic()
        try:
            reading = ' '.join(w['text'] for w in fallback(piece, fallback_budget, psm=6)).strip()
        except Exception as error:
            budget.check()  # Cancellation still stops the whole extraction.
            stats['errors'].append(str(error)[:300])
            continue
        finally:
            # Fallback time is accounted separately; do not let it exhaust the primary deadline.
            budget.deadline += time.monotonic() - started
        before = word['text'] if word is not None else ''
        if len(stats['readings']) < 300:
            stats['readings'].append([before, reading])
        if not reading:
            stats['rejected'] += 1
            continue
        if word is None:
            raw.append(dict(text=reading, confidence=0, bbox=[0, 0, crop.width, crop.height],
                            ocr_fallback='Florence-2 proposal (Tesseract read nothing)'))
            stats['proposed'] += 1
            continue
        if _same_token(before, reading):
            # Two independent engines agree: confirmed, no longer flagged as low confidence.
            raw[raw.index(word)] = dict(word, confidence=max(word['confidence'], 70),
                                       ocr_confirmed='Florence-2 agrees')
            stats['agreed'] += 1
        else:
            raw[raw.index(word)] = dict(word, ocr_alternative=reading)
            stats['disagreed'] += 1


def _same_token(a, b):
    """Equal ignoring case, spaces and trailing punctuation (Florence adds '.' and ':')."""
    norm = lambda s: ''.join(s.split()).casefold().rstrip('.:;,!')
    return bool(norm(a)) and norm(a) == norm(b)


def _fallback_summary(stats):
    message = (f"Florence-2 second opinion on {stats['attempted']} uncertain word(s): "
               f"{stats['agreed']} confirmed, {stats['disagreed']} kept Tesseract's reading with "
               f"Florence's alternative shown for review, {stats['proposed']} empty cell(s) "
               f"given a proposal to check.")
    if stats['skipped']:
        message += f" {stats['skipped']} more uncertain word(s) were not checked (limit or error)."
    if stats['errors']:
        message += f" Florence stopped after an error: {stats['errors'][0]}"
    return message


def main(argv=None):
    parser = argparse.ArgumentParser(description='Opt-in table-aware OCR of original scanned PDF')
    parser.add_argument('pdf')
    parser.add_argument('--dpi', type=int, default=None)
    parser.add_argument('--pack', default='auto')
    parser.add_argument('--profile')
    parser.add_argument('--output')
    parser.add_argument('--remember', action='store_true', help='Persist DPI for GUI and CLI')
    args = parser.parse_args(argv)
    from PyQt6.QtCore import QSettings
    from pdftotable import PDFToTable
    settings = QSettings('Summit', 'FormConverter')
    dpi = args.dpi if args.dpi is not None else settings.value('table_ocr_dpi', 350, type=int)
    Options(dpi=dpi)
    if args.remember:
        settings.setValue('table_ocr_dpi', dpi)
    result = PDFToTable(args.pdf, args.pack, args.profile, table_ocr=True, ocr_dpi=dpi)
    print(result.to_table(args.output))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
